# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Declarative scenarios over the existing core, with durable step recovery."""
from __future__ import annotations

import asyncio
import json
import math
from typing import Literal, get_args, get_origin

from pydantic import Field, JsonValue, TypeAdapter, ValidationError, field_validator, model_validator, model_serializer

from .config import StrictModel, TelyxError
from .diagnostic import exception_details, failure_log
from .bot_api import contains_token, redact_json
from .authority import has_related_route_evidence
from .models import BOT_ACTOR_METHODS, INTERACTION_ACTIONS, AccountScope, Scope, REQUESTS, CORE_METHODS, DURABLE_OPERATIONS, PARTICIPANT_MUTATIONS, PARTICIPANT_ACTIONS, CHAT_ACTIONS, WaitArgs, MediaItem, decode_media_content, validation_issues, FILE_MUTATIONS, ACCOUNT_FILE_MUTATIONS, PAYLOAD_MUTATIONS
from .store import digest, encode, now
from .backend import BackendAssertion, assert_backend, hook_for
from .predicates import Assertion
from .message_content import TextContent, FormattingEntity, validate_text_spans
from .values import MISSING, select_path
from .scenario_results import ScenarioViewRequest, scenario_result_view, scenario_step_failed


SCENARIO_ACTIONS = frozenset(name for name, spec in CORE_METHODS.items() if spec.scenario) | {"assert", "backend_assert", "fixture"}

ScenarioState = Literal["passed", "failed", "running", "interrupted", "cancelled"]


class PeerScopeReference(AccountScope):
    """An exact scope returned by an earlier verified peer association."""
    target_from: str = Field(min_length=1)


class ExpectedFailure(StrictModel):
    kind: str = Field(min_length=1)
    provider_error: str | None = Field(default=None, min_length=1)

    def matches(self, response):
        # Unknown or pending remote/local effects can never pass a negative
        # test, even if the caller expected that particular failure code.
        error = response.get("error") or {}
        return (response.get("ok") is False
                and response.get("outcome") in (None, "provider_rejected", "not_submitted")
                and error.get("kind") not in ("outcome_unknown", "registry_commit_unconfirmed",
                                              "journal_write_failed", "interrupted_operation")
                and error.get("kind") == self.kind
                and (self.provider_error is None or error.get("provider_error") == self.provider_error))


class Step(StrictModel):
    id: str = Field(min_length=1)
    action: str = Field(json_schema_extra={"enum": sorted(SCENARIO_ACTIONS)})
    scope: Scope | PeerScopeReference | AccountScope | str | None = None
    args: dict[str, JsonValue] = Field(default_factory=dict)
    expect_error: ExpectedFailure | None = None
    phase: Literal["setup","main","compensation","teardown"] = "main"
    parallel_group: str | None = Field(default=None,min_length=1)
    parallel_lane: str | None = Field(default=None,min_length=1,
        description="Sequential lane within a parallel group; unnamed members remain independent.")
    when: dict[str,JsonValue] | None = Field(default=None,
        description="An Assertion comparison against literals or earlier step results; false skips the step.")

    @model_serializer(mode="wrap")
    def compatible_shape(self, handler):
        value = handler(self)
        if self.expect_error is None:
            value.pop("expect_error", None)
        if self.phase=="main":
            value.pop("phase",None)
        for key in ("parallel_group","parallel_lane","when"):
            if value[key] is None:
                value.pop(key,None)
        return value

    @field_validator("action")
    @classmethod
    def known_action(cls, value):
        if value not in SCENARIO_ACTIONS:
            raise ValueError("unknown scenario action")
        return value


class ScenarioStatus(StrictModel):
    run_id: str = Field(min_length=1)


class Fixture(StrictModel):
    value: JsonValue

    @model_validator(mode="after")
    def literal_data(self):
        json.dumps(self.value, allow_nan=False)
        if contains_token(self.value):
            raise ValueError("fixture must not contain credentials")
        return self


class ScenarioList(StrictModel):
    scope: Scope | AccountScope | None = None
    status: ScenarioState | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, gt=0)


class ScenarioRun(ScenarioStatus):
    scopes: dict[str, Scope | AccountScope] = Field(default_factory=dict)
    steps: list[Step] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_plan(self):
        known=set()
        prior_steps={}
        phases=("setup","main","compensation","teardown")
        phase=0
        group=None
        closed_groups=set()
        batch_ids=set()
        lane_ids={}
        for step in self.steps:
            index=phases.index(step.phase)
            if index<phase:
                raise ValueError("scenario phases must be in setup/main/compensation/teardown order")
            if step.parallel_group!=group or index!=phase or group is None:
                if group is not None:
                    closed_groups.add(group)
                known.update(batch_ids)
                batch_ids=set()
                lane_ids={}
                group=step.parallel_group
                if group in closed_groups:
                    raise ValueError("parallel group must be contiguous in one phase")
            phase=index
            if step.parallel_lane is not None and group is None:
                raise ValueError("parallel lane requires a parallel group")
            available=known | lane_ids.get(step.parallel_lane,set()) if step.parallel_lane is not None else known
            if step.id in known or step.id in batch_ids:
                raise ValueError("duplicate step id")
            if isinstance(step.scope, str):
                if step.scope not in self.scopes:
                    raise ValueError("unknown scope alias")
                step.scope = self.scopes[step.scope]
            if (step.action in ("assert", "fixture")) != (step.scope is None):
                raise ValueError("scoped actions require an explicit scope")
            if step.scope is not None:
                spec = CORE_METHODS.get(step.action)
                account_only = spec is not None and not issubclass(spec.model, Scope)
                if isinstance(step.scope, PeerScopeReference):
                    source = prior_steps.get(step.scope.target_from)
                    if (account_only or spec is None or source is None
                            or source.action != "peer_associate" or step.scope.target_from not in available
                            or source.scope.network != step.scope.network
                            or source.scope.account != step.scope.account):
                        raise ValueError("dynamic peer scope must refer to an earlier association on the same account and network")
                elif account_only == isinstance(step.scope, Scope):
                    raise ValueError("action requires its declared account or peer scope")
            required, optional = ARGUMENTS[step.action]
            if not required <= step.args.keys() or step.args.keys() - required - optional:
                raise ValueError("incorrect step arguments")
            if step.action in ("assert", "backend_assert"):
                if len(step.args.keys() & {"equals", "predicate"}) != 1:
                    raise ValueError("provide exactly one comparison")
            if step.action in ("wait_event","account_wait_event") and not step.args.keys() & {"match", "predicate"}:
                raise ValueError("provide a match or predicate")
            if step.action == "fixture":
                Fixture.model_validate(step.args)
            else:
                check_references(step.args, available)
            if step.when is not None:
                check_references(step.when,available)
                validate_condition(step.when)
            batch_ids.add(step.id)
            if step.parallel_lane is not None:
                lane_ids.setdefault(step.parallel_lane,set()).add(step.id)
            prior_steps[step.id] = step
        return self


class MatrixCase(ScenarioStatus):
    scopes: dict[str,Scope | AccountScope] = Field(default_factory=dict)
    fixtures: dict[str,JsonValue] = Field(default_factory=dict)


class ScenarioMatrix(StrictModel):
    """Expand one template into ordinary independently journaled runs."""
    scopes: dict[str,Scope | AccountScope] = Field(default_factory=dict)
    steps: list[Step] = Field(min_length=1)
    cases: list[MatrixCase] = Field(min_length=1)
    parallel: bool = False

    def plans(self):
        ids=[case.run_id for case in self.cases]
        if len(set(ids))!=len(ids):
            raise ValueError("matrix run IDs must be distinct")
        fixture_ids={step.id for step in self.steps if step.action=="fixture"}
        aliases={step.scope for step in self.steps if isinstance(step.scope,str)}
        if set(self.scopes)-aliases:
            raise ValueError("unused matrix scope alias")
        plans=[]
        for case in self.cases:
            if set(case.fixtures)-fixture_ids or set(case.scopes)-aliases:
                raise ValueError("unknown matrix fixture or scope override")
            steps=[step.model_dump(mode="json") for step in self.steps]
            for step in steps:
                if step["id"] in case.fixtures:
                    step["args"]={"value":case.fixtures[step["id"]]}
            plans.append(ScenarioRun.model_validate({"run_id":case.run_id,
                "scopes":{k:v.model_dump() for k,v in {**self.scopes,**case.scopes}.items()},"steps":steps}))
        return plans

    @model_validator(mode="after")
    def valid_cases(self):
        self.plans()
        return self


class ScenarioStatusRequest(ScenarioStatus, ScenarioViewRequest):
    """Public status request; cancellation keeps its original exact schema."""


class ScenarioRunRequest(ScenarioRun, ScenarioViewRequest):
    """Public submission plus a caller-local view of its response."""

    def execution_plan(self):
        # These fields have already passed ScenarioRun's complete validation.
        # Keep presentation out of the execution task and stored plan model.
        return ScenarioRun.model_construct(run_id=self.run_id, scopes=self.scopes, steps=self.steps)


class ScenarioMatrixRequest(ScenarioMatrix, ScenarioViewRequest):
    """Apply the same response view to each ordinary expanded case."""


def action_arguments(model, *, omit=()):
    # Core owns typed argument contracts. Scenario owns literal scope and
    # derived operation ID, plus digest-only download evidence.
    excluded = {"network", "account", "target", "operation_id", *omit}
    fields = {name: field for name, field in model.model_fields.items() if name not in excluded}
    return ({name for name, field in fields.items() if field.is_required()},
            {name for name, field in fields.items() if not field.is_required()})


ARGUMENTS = {
    **{name: action_arguments(spec.model, omit=spec.scenario_omit)
       for name, spec in CORE_METHODS.items() if spec.scenario},
    "assert": action_arguments(Assertion),
    "fixture": action_arguments(Fixture),
    "backend_assert": action_arguments(BackendAssertion),
}


def check_references(value, known):
    if isinstance(value, dict):
        if "$ref" in value:
            if (value.keys() != {"$ref", "path"} or not isinstance(value["$ref"], str)
                    or value["$ref"] not in known or not isinstance(value["path"], list)
                    or any(type(item) not in (str, int) or
                           (type(item) is int and item < 0) for item in value["path"])):
                raise ValueError("invalid or forward step reference")
        else:
            for item in value.values():
                check_references(item, known)
    elif isinstance(value, list):
        for item in value:
            check_references(item, known)
    elif type(value) is float and not math.isfinite(value):
        raise ValueError("non-finite JSON value")


def resolve(value, results):
    if isinstance(value, dict):
        if "$ref" in value:
            if any(contains_token(key) for key in value["path"]):
                raise TelyxError("scenario_sensitive_reference")
            current = select_path(results[value["$ref"]], value["path"])
            if current is MISSING:
                raise TelyxError("scenario_reference_missing", step_id=value["$ref"])
            # Preserve the original private step for history, but never
            # propagate a retained credential or silently replace it with a
            # placeholder in a new assertion, send or other action.
            if contains_token(current):
                raise TelyxError("scenario_sensitive_reference", step_id=redact_json(value["$ref"]))
            # Returned Telegram data is a value, never a new reference or instruction.
            return current
        return {key: resolve(item, results) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve(item, results) for item in value]
    return value


def validate_condition(value):
    literals=dict(value)
    if "actual" in literals:
        literals["actual"]=reference_placeholder(literals["actual"],None)
        if not is_reference_free(literals["actual"]):
            literals["actual"]=None
    if "equals" in literals and not is_reference_free(literals["equals"]):
        literals["equals"]=None
    if "predicate" in literals:
        literals["predicate"]=predicate_literals(literals["predicate"])
    Assertion.model_validate(literals)


def structured_plan(plan):
    return any(step.phase!="main" or step.parallel_group is not None or step.when is not None
               for step in plan.steps)


def plan_fingerprint(plan):
    return digest([step.model_dump(mode="json") for step in plan.steps])


def operation_id(run_id, step_id):
    return "scenario:" + digest([run_id, step_id])


def step_model(action):
    return {"fixture": Fixture, "assert": Assertion, "backend_assert": BackendAssertion,
            "wait_event": WaitArgs,"account_wait_event":WaitArgs}.get(action) or REQUESTS[action]


def wait_args(args):
    # No artificial maximum; use caller's finite observation budget.
    if type(args.get("timeout_seconds")) not in (int, float):
        raise TelyxError("invalid_scenario_step",
                         issues=[{"field": "timeout_seconds", "type": "numeric_type"}])
    return WaitArgs.model_validate(args)


def is_reference_free(value):
    if isinstance(value, dict):
        return "$ref" not in value and all(is_reference_free(item) for item in value.values())
    if isinstance(value, list):
        return all(is_reference_free(item) for item in value)
    return True


def reference_placeholder(value, placeholder):
    return placeholder if isinstance(value, dict) and "$ref" in value else value


def predicate_literals(value):
    """Validate every known structural/typed part, defer only actual references.

    Predicate operators have literal shapes. Values, path components and
    complete child predicates can refer to earlier steps. Placeholders are
    preflight-only and never enter the plan identity or execution.
    """
    if isinstance(value, dict) and "$ref" in value:
        return {"op": "exists"}
    if not isinstance(value, dict):
        return value
    result = dict(value)
    if "path" in result:
        path = reference_placeholder(result["path"], [])
        if isinstance(path, list):
            path = [reference_placeholder(part, 0) for part in path]
        result["path"] = path
    op = result.get("op")
    if op == "glob" and "pattern" in result:
        result["pattern"] = reference_placeholder(result["pattern"], "")
    if op in ("gt", "gte", "lt", "lte", "type") and "value" in result:
        result["value"] = reference_placeholder(result["value"], "null" if op == "type" else 0)
    if op in ("all", "any") and "conditions" in result:
        conditions = reference_placeholder(result["conditions"], [{"op": "exists"}])
        if isinstance(conditions, list):
            conditions = [predicate_literals(child) for child in conditions]
        result["conditions"] = conditions
    if op == "not" and "condition" in result:
        result["condition"] = predicate_literals(result["condition"])
    return result


def entity_literals(value):
    if not isinstance(value, list):
        return value
    result = []
    for item in value:
        item = reference_placeholder(item, {"kind": "MessageEntityBold", "offset": 0, "length": 1})
        if isinstance(item, dict):
            item = dict(item)
            for field, placeholder in (("offset", 0), ("length", 1), ("document_id", 1),
                                       ("url", "reference"), ("language", ""), ("collapsed", False),
                                       ("date", "2000-01-01T00:00:00Z"), ("old_text", ""),
                                       ("relative", False), ("short_time", False),
                                       ("long_time", False), ("short_date", False),
                                       ("long_date", False), ("day_of_week", False)):
                if field in item:
                    item[field] = reference_placeholder(item[field], placeholder)
        result.append(item)
    return result


def validate_media_spans(item):
    caption, entities = item.get("caption", ""), item.get("entities")
    if isinstance(caption, str) and isinstance(entities, list):
        known = [entity for entity in entities if is_reference_free(entity)]
        try:
            validate_text_spans(caption, TypeAdapter(list[FormattingEntity]).validate_python(known))
        except ValueError:
            raise TelyxError("invalid_request") from None


def media_source_literals(item):
    if (item.get("content_base64") is None) == (item.get("artifact") is None):
        raise TelyxError("invalid_request")


def artifact_literals(value):
    if not isinstance(value, dict):
        return value
    return {key: reference_placeholder(item, "0" * 64 if key == "sha256" else 0)
            for key, item in value.items()}


def bot_content_literals(value):
    """Validate known nested content around typed prior-step file references."""
    if isinstance(value,list):
        return [bot_content_literals(item) for item in value]
    if not isinstance(value,dict) or "$ref" in value:
        return value
    placeholders={"file_id":"reference","url":"https://example.invalid/fixture",
                  "filename":"fixture","content_base64":"",
                  "artifact":{"sha256":"0"*64,"size":0},
                  "upload":{"filename":"fixture","content_base64":""}}
    result={}
    for key,item in value.items():
        if key in placeholders:
            item=reference_placeholder(item,placeholders[key])
        result[key]=artifact_literals(item) if key=="artifact" else bot_content_literals(item)
    return result


def native_payload_literals(value, key):
    if not isinstance(value, dict):
        return value
    defaults = {"kind":"contact", "phone_number":"reference", "first_name":"reference",
                "last_name":"", "vcard":"", "latitude":0.0, "longitude":0.0,
                "accuracy_radius":0,"period":60,"heading":90,"proximity_radius":100,
                "title":"reference","address":"reference","provider":"","venue_id":"","venue_type":"",
                "emoji":"dice","message_id":1,"row":0,"column":0,
                "button_key":"reference"}
    if key == "payload" and isinstance(value.get("kind"), dict):
        # Infer the possible typed shape from the known field names; the
        # resolved discriminator is still validated before dispatch.
        defaults["kind"]=("dice" if "emoji" in value else "venue" if "title" in value or "address" in value
                          else "live_location" if "period" in value else "location"
                          if value.keys() & {"latitude","longitude","accuracy_radius"} else "contact")
    return {field:reference_placeholder(item, defaults.get(field)) for field,item in value.items()}


def validate_media_items(value,*,minimum=2,model=MediaItem,maximum=None):
    if not isinstance(value,list) or len(value)<minimum or (maximum is not None and len(value)>maximum):
        raise TelyxError("invalid_request")
    required = {key for key, field in model.model_fields.items() if field.is_required()}
    for item in value:
        if isinstance(item, dict) and "$ref" in item:
            continue
        if not isinstance(item, dict) or not required <= item.keys() or item.keys() - model.model_fields.keys():
            raise TelyxError("invalid_request")
        media_source_literals(item)
        if is_reference_free(item):
            model.model_validate(item)
            continue
        validate_media_spans(item)
        for key, value in item.items():
            if isinstance(value, dict) and "$ref" in value:
                continue
            field = model.model_fields[key]
            literal = entity_literals(value) if key == "entities" else artifact_literals(value) if key == "artifact" else value
            TypeAdapter(field.rebuild_annotation()).validate_python(literal,strict=True)
            if key == "content_base64" and value is not None:
                try:
                    decode_media_content(value)
                except ValueError:
                    raise TelyxError("invalid_request") from None


def references_available(value, results):
    if isinstance(value, dict):
        if "$ref" in value:
            return value["$ref"] in results
        return all(references_available(item, results) for item in value.values())
    if isinstance(value, list):
        return all(references_available(item, results) for item in value)
    return True


def validation_scope(step):
    if isinstance(step.scope, PeerScopeReference):
        return {"network":step.scope.network, "account":step.scope.account,
                "target":"dynamic_reference"}
    return step.scope.model_dump()


def stored_scope(value):
    if value is None:
        return None
    data = json.loads(value)
    return (Scope if "target" in data else AccountScope).model_validate(data)


def validate_resolved_arguments(step, run_id, args):
    # Used for inputs whose literal fixture references are already known.
    # The inserted value is data even if it contains a reserved-looking key.
    if step.action == "assert":
        Assertion.model_validate(args)
    elif step.action == "backend_assert":
        BackendAssertion.model_validate(args)
        if contains_token(args):
            raise TelyxError("backend_sensitive_input")
    elif step.action in ("wait_event","account_wait_event"):
        wait_args(args)
    elif step.action in CORE_METHODS:
        payload = {**validation_scope(step), **args}
        if step.action in DURABLE_OPERATIONS:
            payload["operation_id"] = operation_id(run_id, step.id)
        REQUESTS[step.action].model_validate(payload)


def wait_literals(value):
    if isinstance(value,dict) and "$ref" in value:
        return {"after":0,"match":{"reference":True},"timeout_seconds":0}
    if not isinstance(value,dict):
        return value
    literals=dict(value)
    if "after" in literals:
        literals["after"]=reference_placeholder(literals["after"],0)
    if "timeout_seconds" in literals:
        literals["timeout_seconds"]=reference_placeholder(literals["timeout_seconds"],0)
    if "match" in literals:
        literals["match"]=reference_placeholder(literals["match"],{"reference":True})
    if "predicate" in literals:
        literals["predicate"]=predicate_literals(literals["predicate"])
    return literals


def validate_literals(step, run_id):
    if step.action == "backend_assert":
        model = BackendAssertion
        # Resource authority is literal and validated before any earlier effects.
        if type(step.args["hook"]) is not str or not step.args["hook"]:
            raise TelyxError("invalid_backend_hook_selector")
        if contains_token(step.args):
            raise TelyxError("backend_sensitive_input")
        # Validate every known part of the typed arguments. Only a direct
        # reference can stand for an unknown value; a container with nested
        # references cannot stand for a string, integer or whole path.
        # check_references has already validated the reference syntax.
        literals = dict(step.args)
        literals["correlation"] = reference_placeholder(literals["correlation"], "reference")
        path = reference_placeholder(literals["path"], [])
        if isinstance(path, list):
            path = [reference_placeholder(item, 0) for item in path]
        literals["path"] = path
        if "predicate" in literals:
            literals["predicate"] = predicate_literals(literals["predicate"])
        # The placeholders are only for validation, never for execution
        # or fingerprinting. The same model validates the resolved values.
        model.model_validate(literals)
        return
    elif step.action == "assert":
        literals = dict(step.args)
        if "predicate" in literals:
            literals["predicate"] = predicate_literals(literals["predicate"])
        Assertion.model_validate(literals)
        return
    elif step.action in ("wait_event","account_wait_event"):
        wait_args(wait_literals(step.args))
        return
    elif step.action in CORE_METHODS and CORE_METHODS[step.action].scenario:
        model = REQUESTS[step.action]
        if step.action in ("send", "edit_message"):
            content = {key: value for key, value in step.args.items() if key in TextContent.model_fields}
            if is_reference_free(content):
                TextContent.model_validate(content)
            elif is_reference_free(content["text"]) and isinstance(content.get("entities"), list):
                # A dynamic span does not hide known invalid ranges in
                # other spans. Validate the fully known subset now.
                TextContent.model_validate({"text": content["text"], "entities": [
                    entity for entity in content["entities"] if is_reference_free(entity)]})
        if step.action in FILE_MUTATIONS and step.action!="send_album":
            media_source_literals(step.args)
            validate_media_spans(step.args)
        if step.action == "click":
            keys = {name: reference_placeholder(step.args.get(name), "reference")
                    for name in ("callback_key", "button_key")}
            if (keys["callback_key"] is None) == (keys["button_key"] is None):
                raise TelyxError("invalid_request")
        if is_reference_free(step.args):
            payload = {**validation_scope(step), **step.args}
            if step.action in DURABLE_OPERATIONS:
                payload["operation_id"] = operation_id(run_id, step.id)
            model.model_validate(payload)
            return
    else:
        return
    # Only a direct reference represents an unknown value. Nested references
    # cannot change their enclosing container into a scalar (or a list into
    # a scalar). Validate the known outer shape of core method arguments.
    for key, value in step.args.items():
        if not (isinstance(value, dict) and "$ref" in value):
            if step.action == "send_album" and key == "files":
                validate_media_items(value)
                continue
            if step.action=="bot_actor_send_album" and key=="files":
                from .models import BotActorAlbumItem,validate_bot_album_kinds
                validate_media_items(value,model=BotActorAlbumItem,maximum=10)
                validate_bot_album_kinds(item["media_kind"] for item in value
                    if isinstance(item,dict) and isinstance(item.get("media_kind"),str))
                continue
            if step.action in ("bot_actor_send_media","bot_actor_edit_media") and key=="media":
                validate_media_items([value],minimum=1)
                continue
            field = model.model_fields[key]
            if step.action=="bot_actor_updates_capture" and key=="wait_match" and value is not None:
                wait_args(wait_literals(value))
                continue
            notification = ((step.action=="account_notification_set" and key=="value")
                or (step.action=="dialog_configure" and key=="value" and isinstance(value,dict))
                or (step.action=="topic_notifications_set" and key=="notifications"))
            if notification and isinstance(value,dict):
                from .models import validate_notification_patch
                literal={k:reference_placeholder(v,1 if k in ("sound","stories_sound")
                                                  else "off" if k=="mute_until" else False)
                         for k,v in value.items()}
                validate_notification_patch(literal)
                TypeAdapter(field.rebuild_annotation()).validate_python(literal,strict=True)
                continue
            if step.action=="account_autodownload_set" and key=="value" and isinstance(value,dict):
                from .native_account_media import DOWNLOAD_FLAGS
                literal={k:reference_placeholder(v,False if k in DOWNLOAD_FLAGS else 0)
                         for k,v in value.items()}
                if not literal:
                    raise TelyxError("invalid_request")
                TypeAdapter(field.rebuild_annotation()).validate_python(literal,strict=True)
                continue
            if (step.action in ("bot_actor_member_admin_set","bot_actor_member_permissions_set","bot_actor_chat_permissions_set")
                    and key in ("rights","permissions") and isinstance(value,dict)):
                from .native_bot_membership import ADMIN_FIELDS,PERMISSION_FIELDS,complete_rights
                literal={k:reference_placeholder(v,False) for k,v in value.items()}
                TypeAdapter(field.rebuild_annotation()).validate_python(literal,strict=True)
                complete_rights(literal,ADMIN_FIELDS if key=="rights" else PERMISSION_FIELDS)
                continue
            if key in ("reply_quote","link_preview_options") and isinstance(value,dict):
                from .message_content import ReplyQuote,LinkPreviewOptions
                nested=ReplyQuote if key=="reply_quote" else LinkPreviewOptions
                if set(value)-set(nested.model_fields) or any(
                        field.is_required() and name not in value for name,field in nested.model_fields.items()):
                    raise TelyxError("invalid_scenario_step")
                known={}
                for name,item in value.items():
                    if isinstance(item,dict) and "$ref" in item:
                        continue
                    if name=="entities" and isinstance(item,list):
                        known[name]=[entity for entity in item if is_reference_free(entity)]
                        TypeAdapter(nested.model_fields[name].rebuild_annotation()).validate_python(entity_literals(item),strict=True)
                    else:
                        known[name]=item
                        TypeAdapter(nested.model_fields[name].rebuild_annotation()).validate_python(item,strict=True)
                if key!="reply_quote" or "text" in known:
                    nested.model_validate(known)
                continue
            literal = (bot_content_literals(value) if step.action in BOT_ACTOR_METHODS and key in (
                           "rich_message","media","photo","video","results","result") else
                       entity_literals(value) if key == "entities" else artifact_literals(value) if key == "artifact"
                       else native_payload_literals(value, key) if (step.action in PAYLOAD_MUTATIONS and key in ("payload","button")
                           or step.action=="bot_share_peers" and key=="button")
                       else {k:reference_placeholder(v,"reference" if k=="target" else 1) for k,v in value.items()}
                       if step.action in ACCOUNT_FILE_MUTATIONS and key=="artifact_source" and isinstance(value,dict) else value)
            annotation=field.annotation
            alternatives=get_args(annotation)
            if get_origin(annotation) is not list and len(alternatives)==2 and type(None) in alternatives:
                annotation=next(a for a in alternatives if a is not type(None))
            if (isinstance(literal,list) and get_origin(annotation) is list
                    and not is_reference_free(literal)):
                # Individual elements of an explicitly typed sequence can
                # reference earlier results. Validate every known item now;
                # resolve and validate the entire field before its effect.
                # This cannot make a nested object stand in for a scalar.
                item_type=get_args(annotation)[0]
                for item in literal:
                    if not (isinstance(item,dict) and "$ref" in item):
                        TypeAdapter(item_type).validate_python(item,strict=True)
                for constraint in field.metadata:
                    if ((getattr(constraint,"min_length",0) or 0)>len(literal)
                            or (getattr(constraint,"max_length",None) is not None
                                and len(literal)>constraint.max_length)):
                        raise TelyxError("invalid_request")
            else:
                TypeAdapter(field.rebuild_annotation()).validate_python(literal,strict=True)
            if step.action in FILE_MUTATIONS and key == "content_base64" and value is not None:
                try:
                    decode_media_content(value)
                except ValueError:
                    raise TelyxError("invalid_request") from None


class ScenarioStore:
    """Additive v1 journal tables. No changes to existing operation/event rows."""

    def __init__(self, db):
        self.db = db
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS scenario_runs (
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL, status TEXT NOT NULL, error TEXT
                )
            """)
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS scenario_hook_bindings (
                    run_id TEXT PRIMARY KEY, bindings TEXT NOT NULL
                )
            """)
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS scenario_steps (
                    run_id TEXT NOT NULL, position INTEGER NOT NULL,
                    step_id TEXT NOT NULL, action TEXT NOT NULL,
                    scope TEXT, started_at TEXT NOT NULL, record TEXT,
                    PRIMARY KEY (run_id, position)
                )
            """)
            columns={row[1] for row in self.db.execute("PRAGMA table_info(scenario_runs)")}
            if "cancel_requested" not in columns:
                self.db.execute("ALTER TABLE scenario_runs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
            if "control_scopes" not in columns:
                self.db.execute("ALTER TABLE scenario_runs ADD COLUMN control_scopes TEXT")
            if "control_owner" not in columns:
                self.db.execute("ALTER TABLE scenario_runs ADD COLUMN control_owner TEXT")
            self.db.execute("UPDATE scenario_runs SET status='interrupted',error=? WHERE status='running'",
                            (encode({"kind": "core_restart"}),))

    def run(self, run_id):
        return self.db.execute(
            "SELECT fingerprint,created_at,status,error FROM scenario_runs WHERE id=?", (run_id,)).fetchone()

    def check_plan(self, plan):
        fingerprint = plan_fingerprint(plan)
        row = self.run(plan.run_id)
        if row is not None and row[0] != fingerprint:
            raise TelyxError("scenario_identity_conflict")
        return row, fingerprint

    @staticmethod
    def control_manifest(plan):
        scopes=set()
        for step in plan.steps:
            if isinstance(step.scope,Scope):
                scopes.add(encode(step.scope.model_dump()))
            elif step.scope is not None:
                scopes.add(encode({"network":step.scope.network,"account":step.scope.account}))
            if step.scope is not None and step.action in ("forward_messages","invite_join_reference","inline_query_read","inline_result_send","bot_start"):
                account=step.args.get("source_account",step.scope.account)
                target=step.args.get("source_target")
                if isinstance(account,str) and isinstance(target,str):
                    scopes.add(encode({"network":step.scope.network,"account":account,"target":target}))
            if step.scope is not None and step.action in ACCOUNT_FILE_MUTATIONS:
                source=step.args.get("artifact_source")
                if isinstance(source,dict) and isinstance(source.get("target"),str):
                    scopes.add(encode({"network":step.scope.network,"account":step.scope.account,"target":source["target"]}))
            if step.scope is not None and step.action=="folder_invite_join_reference" and isinstance(step.args.get("source_account"),str):
                scopes.add(encode({"network":step.scope.network,"account":step.args["source_account"]}))
        return encode(sorted(scopes))

    def check_bindings(self, run_id, bindings):
        if not bindings:
            return
        record = self.db.execute(
            "SELECT bindings FROM scenario_hook_bindings WHERE run_id=?", (run_id,)).fetchone()
        saved = json.loads(record[0]) if record else {}
        if any(saved.get(step) != value for step, value in bindings.items()):
            raise TelyxError("backend_hook_configuration_changed")

    def reserve(self, plan, bindings=None, *, checked=None):
        row, fingerprint = self.check_plan(plan) if checked is None else checked
        bindings = bindings or {}
        if row is None:
            with self.db:
                from .authority import is_operator
                self.db.execute("INSERT INTO scenario_runs(id,fingerprint,created_at,status,error,control_scopes,control_owner) VALUES (?,?,?,?,?,?,?)",
                                (plan.run_id, fingerprint, now(), "interrupted",
                                 encode({"kind": "not_started"}),self.control_manifest(plan),
                                 "operator" if is_operator() else "delegated"))
                if bindings:
                    self.db.execute("INSERT INTO scenario_hook_bindings VALUES (?,?)",
                                    (plan.run_id, encode(bindings)))
        else:
            self.check_bindings(plan.run_id, bindings)
        if row is not None and row[2]=="interrupted":
            from .authority import is_operator
            with self.db:
                self.db.execute("UPDATE scenario_runs SET control_scopes=?,control_owner=? WHERE id=? AND status='interrupted'",
                                (self.control_manifest(plan),"operator" if is_operator() else "delegated",plan.run_id))
        return self.run(plan.run_id)

    def list_rows(self, req):
        filters, parameters = [], []
        if req.status is not None:
            filters.append("r.status=?")
            parameters.append(req.status)
        if isinstance(req.scope, Scope):
            filters.append("EXISTS (SELECT 1 FROM scenario_steps s WHERE s.run_id=r.id AND s.scope=?)")
            parameters.append(encode(req.scope.model_dump()))
        elif req.scope is not None:
            filters.append("EXISTS (SELECT 1 FROM scenario_steps s WHERE s.run_id=r.id "
                           "AND json_extract(s.scope,'$.network')=? AND json_extract(s.scope,'$.account')=?)")
            parameters.extend((req.scope.network, req.scope.account))
        where = " WHERE " + " AND ".join(filters) if filters else ""
        # SQL structure comes exclusively from the fixed filters above; all
        # operator-provided values remain parameters.
        query = (
            "SELECT r.id,r.created_at,r.status,"
            "(SELECT count(*) FROM scenario_steps s WHERE s.run_id=r.id),"
            "(SELECT count(*) FROM scenario_steps s WHERE s.run_id=r.id AND s.record IS NOT NULL) "
            "FROM scenario_runs r" + where + " ORDER BY r.created_at,r.id LIMIT ? OFFSET ?"
        )
        return self.db.execute(query, (*parameters, req.limit, req.offset)).fetchall()

    def scopes(self, run_id):
        return [stored_scope(row[0]) for row in self.db.execute(
            "SELECT DISTINCT scope FROM scenario_steps WHERE run_id=? AND scope IS NOT NULL",
            (run_id,))]

    def control_scopes(self,run_id):
        row=self.db.execute("SELECT control_scopes FROM scenario_runs WHERE id=?",(run_id,)).fetchone()
        return [stored_scope(value) for value in json.loads(row[0])] if row and row[0] is not None else None

    def control_owner(self,run_id):
        row=self.db.execute("SELECT control_owner FROM scenario_runs WHERE id=?",(run_id,)).fetchone()
        return row[0] if row else None

    def has_operation(self,run_id,step_id):
        return self.db.execute("SELECT 1 FROM operations WHERE id=?",(operation_id(run_id,step_id),)).fetchone() is not None

    def cancel_requested(self,run_id):
        row=self.db.execute("SELECT cancel_requested FROM scenario_runs WHERE id=?",(run_id,)).fetchone()
        return bool(row and row[0])

    def request_cancel(self,run_id):
        with self.db:
            self.db.execute("UPDATE scenario_runs SET cancel_requested=1 WHERE id=? AND status IN ('running','interrupted')",(run_id,))

    def settle(self,run_id,status,error=None):
        with self.db:
            self.db.execute("UPDATE scenario_runs SET status=?,error=? WHERE id=? AND status='running'",
                            (status,encode(error) if error else None,run_id))

    def running(self, run_id):
        with self.db:
            self.db.execute("UPDATE scenario_runs SET status='running',error=NULL WHERE id=?", (run_id,))

    def interrupt(self, run_id, kind, **details):
        with self.db:
            self.db.execute("UPDATE scenario_runs SET status='interrupted',error=? "
                            "WHERE id=? AND status='running'", (encode({"kind": kind, **details}), run_id))

    def rows(self, run_id):
        return self.db.execute(
            "SELECT position,step_id,action,scope,started_at,record FROM scenario_steps "
            "WHERE run_id=? ORDER BY position", (run_id,)).fetchall()

    def start_step(self, run_id, position, step):
        stamp = now()
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO scenario_steps VALUES (?,?,?,?,?,?,NULL)",
                (run_id, position, step.id, step.action,
                 encode(step.scope.model_dump()) if step.scope else None, stamp))
        started, scope = self.db.execute(
            "SELECT started_at,scope FROM scenario_steps WHERE run_id=? AND position=?",
            (run_id, position)).fetchone()
        if scope != (encode(step.scope.model_dump()) if step.scope else None):
            raise TelyxError("scenario_scope_changed")
        return started

    def finish_step(self, run_id, position, record, status):
        with self.db:
            cursor = self.db.execute(
                "UPDATE scenario_steps SET record=? WHERE run_id=? AND position=? AND record IS NULL",
                (encode(record), run_id, position))
            if cursor.rowcount != 1:
                raise TelyxError("scenario_step_state_conflict")
            self.db.execute("UPDATE scenario_runs SET status=?,error=NULL WHERE id=?", (status, run_id))


class ScenarioRunner:
    def __init__(self, core):
        self.core = core
        self.store = ScenarioStore(core.journal.db)
        self.tasks = {}
        self.cancel_signals = {}

    def checked_scope(self, scope, method="scenario_status"):
        self.core.authority.check(scope, method)
        if isinstance(scope, Scope):
            return self.core.observations.checked_scope(scope)
        self.core.select_account(scope)
        self.core.guard_account(scope)
        return encode([scope.network, scope.account, None])

    def check_related_result(self, scope, action, record, method):
        if scope is not None and record is not None:
            self.check_related_response(scope, action, json.loads(record).get("response", {}), method)

    def check_related_response(self, scope, action, response, method):
        # Pre-submission failures and explicitly skipped steps have no
        # provider result or durable intent. Preserve the original failure;
        # never try to recover a source identity that was not recorded.
        if response.get("ok") is False and all(response.get(field) is None
                for field in ("result","intent","progress")):
            return
        if action in ("wait_event","account_wait_event"):
            if response.get("ok") is True and isinstance(response.get("result"),dict):
                self.core.authority.check_event(scope,method,response["result"])
            return
        if action == "history":
            # History returns a list, unlike the structured native search
            # results. Recheck every retained event against the current grant;
            # a previously authorized scenario is not a new grant.
            if response.get("ok") is True and isinstance(response.get("result"),list):
                for event in response["result"]:
                    self.core.authority.check_event(scope,method,event)
            return
        if (isinstance(scope,Scope)
                and action not in PARTICIPANT_ACTIONS | CHAT_ACTIONS | INTERACTION_ACTIONS | BOT_ACTOR_METHODS | {"click","download_media","download_artifact","forward_messages"}
                and not has_related_route_evidence(response.get("result"),response.get("intent"),response.get("progress"))):
            return
        self.core.authority.check_related_evidence(scope, method, action, response.get("result"),
                                                  response.get("intent"),response.get("progress"))

    def resolve_peer_scope(self, scope, results):
        if not isinstance(scope, PeerScopeReference):
            return scope
        source = results.get(scope.target_from) or {}
        value = source.get("result") or {}
        if (source.get("ok") is not True or value.get("network") != scope.network
                or value.get("account") != scope.account or type(value.get("marked_id")) is not int
                or not isinstance(value.get("target"), str)):
            raise TelyxError("scenario_peer_reference_unverified")
        actual = Scope(network=scope.network, account=scope.account, target=value["target"])
        self.checked_scope(actual, "scenario_run")
        if self.core.authority.known_peer(actual, actual.target) != value["marked_id"]:
            raise TelyxError("scenario_peer_reference_changed")
        return actual

    def list_runs(self, req):
        if req.scope is not None:
            self.checked_scope(req.scope, "scenario_list")
        rows = self.store.list_rows(req)
        runs = []
        skipped = 0
        for run_id, created_at, status, started, finished in rows:
            try:
                for scope in self.store.scopes(run_id):
                    self.checked_scope(scope, "scenario_list")
                for _, _, action, scope_json, _, record in self.store.rows(run_id):
                    scope = stored_scope(scope_json)
                    self.check_related_result(scope, action, record, "scenario_list")
            except TelyxError:
                # Don't expose a reconfigured/removed identity's run ID or
                # details through a new discovery surface.
                skipped += 1
                continue
            runs.append({"run_id": run_id, "created_at": created_at,
                         "status": status, "started_steps": started,
                         "finished_steps": finished})
        return redact_json({"ok": True, "result": {
            "runs": runs, "basis": "local_journal",
            "next_offset": req.offset + len(rows) if len(rows) == req.limit else None,
            "skipped_unavailable": skipped}})

    def status(self, run_id, *, method="scenario_status", result_view=None):
        return scenario_result_view(self._status_snapshot(run_id, method=method), result_view)

    def _status_snapshot(self, run_id, *, method):
        # Shared authorized evidence, before response-only presentation.
        row = self.store.run(run_id)
        if row is None:
            self.core.journal.require_new_id(run_id)
            raise TelyxError("unknown_scenario")
        task = self.tasks.get(run_id)
        if row[2] == "running" and (task is None or task.done()):
            self.store.interrupt(run_id, "inactive_run")
            row = self.store.run(run_id)
        steps = []
        for _, step_id, action, scope_json, stamp, record in self.store.rows(run_id):
            scope = stored_scope(scope_json)
            if scope:
                self.checked_scope(scope, method)
            if record is None:
                item = {"id": step_id, "action": action,
                        "scope": scope.model_dump() if scope else None,
                        "started_at": stamp, "response": None}
                if action in DURABLE_OPERATIONS:
                    item["operation_id"] = operation_id(run_id, step_id)
                steps.append(item)
            else:
                item = json.loads(record)
                self.check_related_result(scope, action, record, method)
                steps.append(item)
        result = {"ok": row[2] == "passed", "run_id": run_id,
                  "status": row[2], "created_at": row[1], "steps": steps}
        if row[3] is not None:
            result["error"] = json.loads(row[3])
        if self.store.cancel_requested(run_id):
            result["cancel_requested"]=True
        return result

    def cancel(self,run_id):
        row=self.store.run(run_id)
        if row is None:
            self.core.journal.require_new_id(run_id)
            raise TelyxError("unknown_scenario")
        scopes=self.store.control_scopes(run_id)
        from .authority import is_operator
        if row[2] in ("running","interrupted") and not is_operator():
            if scopes is None or self.store.control_owner(run_id) is None:
                raise TelyxError("scenario_control_scope_unavailable")
            if self.store.control_owner(run_id)=="operator":
                raise TelyxError("operator_required")
        for scope in scopes or self.store.scopes(run_id):
            self.checked_scope(scope,"scenario_cancel")
        self.status(run_id,method="scenario_cancel")
        self.store.request_cancel(run_id)
        if run_id in self.cancel_signals:
            self.cancel_signals[run_id].set()
        return redact_json({"ok":True,"result":{"run_id":run_id,
                "cancel_requested":self.store.cancel_requested(run_id),
                "status":self.store.run(run_id)[2],
                "basis":"cooperative_scenario_boundary"}})

    def preflight(self,plan):
        checked = self.store.check_plan(plan)
        if checked[0] is None:
            self.core.journal.require_new_id(plan.run_id)
        current = self._status_snapshot(plan.run_id, method="scenario_run") if checked[0] is not None else None
        if current and (current.get("error") or {}).get("kind")=="restored_snapshot_requires_reconciliation":
            # Missing steps may have executed after the snapshot. Preserve
            # the old run and require explicit new intent after reconciliation.
            raise TelyxError("restored_snapshot_requires_reconciliation")
        replay = current is not None and current["status"] in ("passed", "failed", "running", "cancelled")
        completed = ({step_id for _, step_id, _, _, _, record in self.store.rows(plan.run_id)
                      if record is not None} if current is not None and not replay else set())
        # Always validate scope selectors. Historical terminal evidence and
        # completed steps are not revalidated against newer argument rules.
        fixtures = {}
        for index, step in enumerate(plan.steps):
            try:
                if step.scope:
                    self.core.authority.check(step.scope, "scenario_run")
                    if isinstance(step.scope, Scope):
                        self.core.select(step.scope)
                    else:
                        self.core.select_account(step.scope)
                    if not replay and step.id not in completed:
                        self.core.authority.check(step.scope, step.action)
                        # Known account peer selectors can be authorized now,
                        # before any earlier step causes an effect.
                        if step.action in ("peer_associate", "peer_resolve", "peer_history","contact_add","contact_remove","block_read","block_set") and type(step.args.get("marked_id")) is int:
                            self.core.authority.check(step.scope, step.action, marked_id=step.args["marked_id"])
                        if step.action=="folder_set" or step.action.startswith("folder_"):
                            for field in ("pinned_peer_ids","include_peer_ids","exclude_peer_ids","peer_ids"):
                                for identifier in step.args.get(field,[]) if isinstance(step.args.get(field),list) else []:
                                    if type(identifier) is int:
                                        self.core.authority.check(step.scope,step.action,marked_id=identifier)
                        if step.action in BOT_ACTOR_METHODS:
                            for field in ("chat_id","source_chat_id","user_id","sender_id","managed_bot_id"):
                                identifier=step.args.get(field)
                                if type(identifier) is int:
                                    self.core.authority.check(step.scope,step.action,marked_id=identifier)
                            for identifier in step.args.get("added_user_ids",[]) if isinstance(step.args.get("added_user_ids"),list) else []:
                                if type(identifier) is int:
                                    self.core.authority.check(step.scope,step.action,marked_id=identifier)
                        if step.action=="close_friends_set":
                            for identifier in step.args.get("peer_ids",[]) if isinstance(step.args.get("peer_ids"),list) else []:
                                if type(identifier) is int:
                                    self.core.authority.check(step.scope,step.action,marked_id=identifier)
                        if step.action=="account_privacy_set" and isinstance(step.args.get("rules"),list):
                            for rule in step.args["rules"]:
                                if isinstance(rule,dict) and isinstance(rule.get("peer_ids"),list):
                                    for identifier in rule["peer_ids"]:
                                        if type(identifier) is int:
                                            self.core.authority.check(step.scope,step.action,marked_id=identifier)
                        if step.action=="chat_create":
                            self.core.authority.check_peer_result(step.scope,step.action,None)
                            for identifier in step.args.get("initial_member_ids",[]) if isinstance(step.args.get("initial_member_ids",[]),list) else []:
                                if type(identifier) is int:
                                    self.core.authority.check(step.scope,step.action,marked_id=identifier)
                        if (step.action=="participant_read" or step.action in PARTICIPANT_MUTATIONS) and type(step.args.get("participant_id")) is int:
                            self.core.authority.check(step.scope,step.action,marked_id=step.args["participant_id"])
                        if step.action=="community_create":
                            self.core.authority.check_peer_result(step.scope,step.action,None)
                        if step.action in ("community_link_set","community_request_decide") and type(step.args.get("marked_id")) is int:
                            self.core.authority.check(step.scope,step.action,marked_id=step.args["marked_id"])
                        if step.action=="community_participant_chats" and type(step.args.get("participant_id")) is int:
                            self.core.authority.check(step.scope,step.action,marked_id=step.args["participant_id"])
                        for field in ("thread_peer_id","source_thread_peer_id","send_as_id"):
                            if type(step.args.get(field)) is int:
                                self.core.authority.check(step.scope,step.action,marked_id=step.args[field])
                        if step.action=="chat_discussion_set" and type(step.args.get("group_id")) is int:
                            self.core.authority.check(step.scope,step.action,marked_id=step.args["group_id"])
                        if step.action.startswith("invite_admin_") and type(step.args.get("admin_id")) is int:
                            self.core.authority.check(step.scope,step.action,marked_id=step.args["admin_id"])
                    if step.action=="invite_join_reference" and all(
                            isinstance(step.args.get(name),str) for name in ("source_account","source_target")):
                        source=Scope(network=step.scope.network,account=step.args["source_account"],
                                     target=step.args["source_target"])
                        source_method="scenario_run" if replay or step.id in completed else "invite_admin_link"
                        self.core.authority.check(source,source_method)
                        if type(step.args.get("admin_id")) is int:
                            self.core.authority.check(source,source_method,marked_id=step.args["admin_id"])
                        self.core.select(source)
                    if step.action in ACCOUNT_FILE_MUTATIONS:
                        source=step.args.get("artifact_source")
                        if isinstance(source,dict) and isinstance(source.get("target"),str):
                            selected=Scope(network=step.scope.network,account=step.scope.account,target=source["target"])
                            source_method="scenario_run" if replay or step.id in completed else step.action
                            self.core.authority.check(selected,source_method)
                            if type(source.get("thread_peer_id")) is int:
                                self.core.authority.check(selected,source_method,marked_id=source["thread_peer_id"])
                            self.core.select(selected)
                    if step.action=="folder_invite_join_reference" and isinstance(step.args.get("source_account"),str):
                        source=AccountScope(network=step.scope.network,account=step.args["source_account"])
                        source_method="scenario_run" if replay or step.id in completed else "folder_invite_link"
                        self.core.authority.check(source,source_method)
                        self.core.select_account(source)
                    if step.action in ("forward_messages","inline_query_read","inline_result_send","bot_start") and isinstance(step.args.get("source_target"), str):
                        source = Scope(network=step.scope.network, account=step.scope.account,
                                       target=step.args["source_target"])
                        self.core.authority.check(source, "scenario_run" if replay or step.id in completed else step.action)
                        self.core.select(source)
                if step.action == "fixture":
                    fixtures[step.id] = {"ok": True, "result": step.args["value"]}
                elif not replay and step.id not in completed:
                    validate_literals(step, plan.run_id)
                    if step.when is not None and references_available(step.when,fixtures):
                        Assertion.model_validate(resolve(step.when,fixtures))
                    if fixtures and not is_reference_free(step.args) and references_available(step.args, fixtures):
                        validate_resolved_arguments(step, plan.run_id, resolve(step.args, fixtures))
            except ValidationError as exc:
                model = step_model(step.action)
                raise TelyxError("invalid_request", stage="scenario_preflight",
                                 step_index=index, action=step.action,
                                 issues=validation_issues(exc, model)) from None
            except TelyxError as exc:
                details = {**exc.details, "stage": "scenario_preflight",
                           "step_index": index, "action": step.action}
                kind = details.pop("kind")
                raise TelyxError(kind, **details) from None
        if replay:
            return checked,current,True,{}
        bindings = {}
        for index, step in enumerate(plan.steps):
            if step.action == "backend_assert" and step.id not in completed:
                try:
                    self.core.guard_evidence(step.scope)
                    hook = hook_for(self.core, step.scope, step.args["hook"])
                    bindings[step.id] = digest(hook.model_dump())
                except TelyxError as exc:
                    details = dict(exc.details)
                    raise TelyxError(details.pop("kind"), **details, stage="scenario_preflight",
                                     step_index=index, action=step.action) from None
        # Retained source compatibility is part of preflight, not merely
        # reservation. Matrix preflight must discover a known rejection
        # before a different case can reserve or submit an effect.
        if checked[0] is not None:
            self.store.check_bindings(plan.run_id, bindings)
        return checked,current,False,bindings

    async def matrix(self,req, *, result_view=None):
        plans=req.plans()
        # Validate every case before any case submits an effect.
        for index, plan in enumerate(plans):
            try:
                self.preflight(plan)
            except TelyxError as exc:
                details = {**exc.details, "case_index": index}
                raise TelyxError(details.pop("kind"), **details) from None
        async def case_run(plan):
            try:
                return await self.run(plan)
            except TelyxError as exc:
                # A concurrent authority/registry change can affect a case
                # after preflight. Keep its explicit ID and other outcomes.
                return {"ok":False,"error":exc.details}
        if req.parallel:
            responses=await asyncio.gather(*(case_run(plan) for plan in plans))
        else:
            responses=[]
            for plan in plans:
                responses.append(await case_run(plan))
        # An early case can finish before another case awaits provider I/O.
        # Re-read the retained result under current scenario authority after
        # all cases settle, preserving already submitted effects.
        for index, (plan, response) in enumerate(zip(plans, responses)):
            if "steps" in response:
                try:
                    responses[index] = self.status(plan.run_id, method="scenario_run", result_view=result_view)
                except TelyxError as exc:
                    responses[index] = {"ok": False, "error": exc.details}
        rows=[{"run_id":plan.run_id,"status":response.get("status","rejected"),
               "response":response} for plan,response in zip(plans,responses)]
        ok=all(row["status"]=="passed" and row["response"]["ok"] for row in rows)
        return redact_json({"ok":ok,"result":{"cases":rows,"parallel":req.parallel,
                           "basis":"independent_scenario_runs"},
                           **({} if ok else {"error":{"kind":"scenario_matrix_incomplete"}})})

    async def run(self, plan, *, result_view=None):
        checked,current,replay,bindings=self.preflight(plan)
        if replay:
            return scenario_result_view(current, result_view)
        # Bind all unfinished source selections before executing any effect.
        self.store.reserve(plan, bindings, checked=checked)
        self.store.running(plan.run_id)
        keys = {encode([step.scope.network, step.scope.account,
                        getattr(step.scope,"target",None)])
                for step in plan.steps if isinstance(step.scope, AccountScope)}
        keys.update(encode([step.scope.network, step.scope.account, step.args["source_target"]])
                    for step in plan.steps if step.action in ("forward_messages","inline_query_read","inline_result_send","bot_start")
                    and isinstance(step.args.get("source_target"), str))
        keys.update(encode([step.scope.network,step.scope.account,step.args["artifact_source"]["target"]])
                    for step in plan.steps if step.action in ACCOUNT_FILE_MUTATIONS
                    and isinstance(step.args.get("artifact_source"),dict)
                    and isinstance(step.args["artifact_source"].get("target"),str))
        keys.update(encode([step.scope.network,step.args["source_account"],None])
                    for step in plan.steps if step.action in ("folder_invite_join_reference","invite_join_reference")
                    and isinstance(step.args.get("source_account"),str))
        for key in keys:
            self.core.hold_scope(key)
        signal=asyncio.Event()
        if self.store.cancel_requested(plan.run_id):
            signal.set()
        self.cancel_signals[plan.run_id]=signal
        task = asyncio.create_task(self.execute(plan))
        self.tasks[plan.run_id] = task
        def finished(done):
            if self.tasks.get(plan.run_id) is done:
                self.tasks.pop(plan.run_id, None)
                self.cancel_signals.pop(plan.run_id,None)
            for key in keys:
                self.core.release_scope(key)
        task.add_done_callback(finished)
        result = await asyncio.shield(task)
        return self.status(plan.run_id, method="scenario_run", result_view=result_view) if "steps" in result else result

    async def execute(self,plan):
        structured=structured_plan(plan)
        results={};records={}
        try:
            started={}
            for pos,step_id,_,scope_json,_,raw in self.store.rows(plan.run_id):
                started[step_id]=stored_scope(scope_json)
                if raw is not None:
                    record=json.loads(raw)
                    records[step_id]=record
                    results[step_id]=record["response"]
            def uncertain(record):
                return record["response"].get("outcome") in ("outcome_unknown","local_effect_unknown","pending")
            pos=0
            while pos<len(plan.steps):
                if not self.core.accepting:
                    raise asyncio.CancelledError()
                first=plan.steps[pos]
                end=pos+1
                if first.parallel_group is not None:
                    while end<len(plan.steps) and plan.steps[end].parallel_group==first.parallel_group:
                        end+=1
                batch=[(i,plan.steps[i]) for i in range(pos,end) if plan.steps[i].id not in records]
                if not batch:
                    pos=end
                    continue
                # Reconcile already submitted siblings before settling the
                # batch, even if a sibling had failed or cancellation arrived.
                unresolved=any(uncertain(record) for record in records.values())
                cancelled=self.store.cancel_requested(plan.run_id)
                prior_failed=any(scenario_step_failed(records[step.id]) for step in plan.steps[:pos] if step.id in records)
                reason=None
                if not structured:
                    if unresolved or prior_failed:
                        self.store.settle(plan.run_id,"failed")
                        return self.status(plan.run_id,method="scenario_run")
                    if cancelled and not any(self.store.has_operation(plan.run_id,step.id) for _,step in batch):
                        self.store.settle(plan.run_id,"cancelled",{"kind":"scenario_cancelled"})
                        return self.status(plan.run_id,method="scenario_run")
                if unresolved:
                    reason="prior_effect_unsettled"
                elif first.phase in ("setup","main") and (prior_failed or cancelled):
                    reason="cancel_requested" if cancelled else "prior_step_failed"
                elif first.phase=="compensation" and not (prior_failed or cancelled):
                    reason="compensation_not_needed"
                # Every parallel member sees the same prior-batch snapshot.
                # No child can read a sibling's not-yet-committed result.
                prior={step.id:results[step.id] for step in plan.steps[:pos] if step.id in results}
                if unresolved:
                    # Do not start additional steps after an uncertain
                    # external effect. Only recover a retained submitted ID.
                    batch=[(i,step) for i,step in batch if self.store.has_operation(plan.run_id,step.id)]
                    if not batch:
                        self.store.settle(plan.run_id,"failed",{"kind":"scenario_effect_unsettled"})
                        return self.status(plan.run_id,method="scenario_run")
                # Ordinary groups can also be only partially submitted when
                # interrupted. Use the same reconciliation barrier as named
                # lanes before launching any previously unsubmitted sibling.
                if first.parallel_group is not None and (
                        any(step.parallel_lane is not None for step in plan.steps[pos:end])
                        or any(self.store.has_operation(plan.run_id,step.id) for _,step in batch)):
                    interrupted=await self.execute_parallel_group(plan.run_id,plan.steps,pos,end,
                        prior,records,results,started,reason,scenario_step_failed,uncertain)
                    if interrupted:
                        self.store.interrupt(plan.run_id,interrupted)
                        return self.status(plan.run_id,method="scenario_run")
                    pos=end
                    continue
                tasks=[]
                for i,step in batch:
                    recovering=self.store.has_operation(plan.run_id,step.id)
                    tasks.append(asyncio.create_task(self.execute_record(plan.run_id,i,step,prior,
                        None if recovering else reason,started_scope=started.get(step.id),
                        recovering=recovering,structured=structured)))
                try:
                    completed=await asyncio.gather(*tasks,return_exceptions=True)
                finally:
                    # Core shutdown can cancel reads/waits. Core owns any
                    # already dispatched mutations and drains them separately.
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    if tasks:
                        await asyncio.gather(*tasks,return_exceptions=True)
                for (_,step),record in zip(batch,completed):
                    if isinstance(record,BaseException):
                        raise record
                    if isinstance(record,str):
                        self.store.interrupt(plan.run_id,record)
                        return self.status(plan.run_id,method="scenario_run")
                    records[step.id]=record
                    results[step.id]=record["response"]
                pos=end
            if any(uncertain(record) for record in records.values()):
                self.store.settle(plan.run_id,"failed",{"kind":"scenario_effect_unsettled"} if structured else None)
            elif any(scenario_step_failed(record) for record in records.values()):
                self.store.settle(plan.run_id,"failed")
            elif self.store.cancel_requested(plan.run_id):
                self.store.settle(plan.run_id,"cancelled",{"kind":"scenario_cancelled"})
            else:
                self.store.settle(plan.run_id,"passed")
            return self.status(plan.run_id,method="scenario_run")
        except asyncio.CancelledError:
            try:
                self.store.interrupt(plan.run_id,"core_stopping")
            except Exception:
                # Startup recovery handles a durable running row.
                pass
            raise
        except TelyxError as exc:
            try:
                self.store.interrupt(plan.run_id,"identity_or_state_error")
            except Exception:
                pass
            return {"ok":False,"run_id":plan.run_id,"error":exc.details}
        except Exception as exc:
            details={"stage":"scenario_execute",**exception_details(exc)}
            failure_log("scenario_interrupted",{"kind":"scenario_execution_interrupted",**details},correlation=plan.run_id)
            try:
                self.store.interrupt(plan.run_id,"scenario_execution_interrupted",**details)
                return self.status(plan.run_id,method="scenario_run")
            except TelyxError as exc:
                return {"ok":False,"run_id":plan.run_id,"error":exc.details}
            except Exception as recovery:
                return {"ok":False,"run_id":plan.run_id,"status":"outcome_unknown",
                        "error":{"kind":"scenario_journal_unavailable",**details,
                                 "recovery_error":exception_details(recovery)}}

    async def execute_parallel_group(self,run_id,steps,start,end,prior,records,results,started,
                            reason,failed,uncertain):
        # Each named lane has an ordered dependency chain; unnamed members
        # retain the independent sibling semantics of a legacy group.
        lanes={}
        for position in range(start,end):
            step=steps[position]
            key=("lane",step.parallel_lane) if step.parallel_lane is not None else ("step",step.id)
            lanes.setdefault(key,[]).append((position,step))
        interrupted=None
        # On resumption, settle retained operation IDs before allowing any
        # fresh lane work. An incomplete predecessor of a submitted step
        # would violate the durable lane ordering invariant.
        retained=set()
        for items in lanes.values():
            incomplete=False
            for _,step in items:
                if step.id in records:
                    continue
                if self.store.has_operation(run_id,step.id):
                    if incomplete:
                        raise TelyxError("scenario_recovery_order_invalid")
                    retained.add(step.id)
                incomplete=True
        reconciled=asyncio.Event()
        if not retained:
            reconciled.set()

        async def lane(items):
            nonlocal interrupted
            try:
                await sequence(items)
            except BaseException:
                # Unexpected journal/identity errors must not launch more
                # effects in other lanes while submitted work drains.
                interrupted=interrupted or "scenario_lane_interrupted"
                reconciled.set()
                raise

        async def sequence(items):
            nonlocal interrupted
            local=dict(prior)
            lane_failed=False
            for position,step in items:
                if not self.core.accepting:
                    raise asyncio.CancelledError()
                record=records.get(step.id)
                if record is None:
                    recovering=step.id in retained
                    if not recovering:
                        await reconciled.wait()
                    # An unresolved or interrupted sibling must never cause
                    # a new effect, but already dispatched IDs still drain.
                    if not recovering and (interrupted or any(uncertain(r) for r in records.values())):
                        continue
                    skip=None if recovering else reason
                    if not recovering and skip is None and step.phase in ("setup","main"):
                        if self.store.cancel_requested(run_id):
                            skip="cancel_requested"
                        elif lane_failed:
                            skip="prior_step_failed"
                    record=await self.execute_record(run_id,position,step,local,skip,
                        started_scope=started.get(step.id),recovering=recovering,structured=True)
                    if isinstance(record,str):
                        interrupted=interrupted or record
                    else:
                        records[step.id]=record
                        results[step.id]=record["response"]
                    if recovering:
                        retained.remove(step.id)
                        if not retained:
                            reconciled.set()
                    if isinstance(record,str):
                        continue
                local[step.id]=record["response"]
                lane_failed=lane_failed or failed(record)

        tasks=[asyncio.create_task(lane(items)) for items in lanes.values()]
        try:
            completed=await asyncio.gather(*tasks,return_exceptions=True)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
        for item in completed:
            if isinstance(item,BaseException):
                raise item
        return interrupted

    async def execute_record(self,run_id,position,step,results,reason,*,started_scope=None,recovering=False,structured=True):
        # Evaluate the condition before resolving effect arguments or a
        # resource that was intentionally not created on this path.
        error=None
        if reason is None and step.when is not None and not recovering:
            try:
                condition=Assertion.model_validate(resolve(step.when,results))
                if not condition.compare(condition.actual)["ok"]:
                    reason="condition_false"
            except (TelyxError,ValidationError,ValueError,KeyError) as exc:
                error={"kind":"scenario_condition_unresolved",
                       **({"cause":exc.details["kind"]} if isinstance(exc,TelyxError) else {})}
        dynamic=isinstance(step.scope,PeerScopeReference)
        if dynamic:
            # A skipped branch has no resolved remote identity. Persist the
            # declared account scope rather than invent a target association.
            if reason is not None or error is not None:
                step=step.model_copy(update={"scope":started_scope or AccountScope(network=step.scope.network,account=step.scope.account)})
            else:
                try:
                    step=step.model_copy(update={"scope":self.resolve_peer_scope(step.scope,results)})
                except TelyxError as exc:
                    if not structured:
                        raise
                    error=exc.details
                    step=step.model_copy(update={"scope":started_scope or AccountScope(network=step.scope.network,account=step.scope.account)})
        stamp=self.store.start_step(run_id,position,step)
        start=asyncio.get_running_loop().time()
        key=None
        if isinstance(step.scope,Scope):
            key=encode([step.scope.network,step.scope.account,step.scope.target])
            self.core.hold_scope(key)
        try:
            if reason is not None:
                response={"ok":False,"error":{"kind":"step_skipped","reason":reason}}
            elif error is not None:
                response={"ok":False,"error":error}
            else:
                args=step.args if step.action=="fixture" else resolve(step.args,results)
                response=await self.execute_step(run_id,step,args,stamp,
                    cancellable=step.phase in ("setup","main"))
                if (step.scope is not None and step.action not in DURABLE_OPERATIONS
                        and (response.get("ok") or response.get("result") is not None)):
                    # A nested wait may have completed in another task,
                    # followed by an await to drain cancellation helpers.
                    # Revalidate before a NEW read becomes journal evidence.
                    self.checked_scope(step.scope, "scenario_run")
                    self.core.authority.check(step.scope, step.action)
                    self.check_related_response(step.scope, step.action, response, step.action)
        except TelyxError as exc:
            response={"ok":False,"error":exc.details}
        except ValidationError as exc:
            response={"ok":False,"error":{"kind":"invalid_scenario_step","stage":"scenario_step_validation",
                      "issues":validation_issues(exc,step_model(step.action))}}
        except (ValueError,TypeError,OverflowError,KeyError) as exc:
            response={"ok":False,"error":{"kind":"invalid_scenario_step","stage":"scenario_step_execution",
                      **exception_details(exc)}}
        finally:
            if key is not None:
                self.core.release_scope(key)
        if response.get("outcome")=="pending":
            return "operation_pending"
        if response.get("error",{}).get("kind")=="core_stopping" and "outcome" not in response:
            return "core_stopping"
        if recovering and (
                response.get("operation_id") != operation_id(run_id,step.id)
                or response.get("outcome") not in
                    ("confirmed","provider_rejected","not_submitted","outcome_unknown","local_effect_unknown")):
            # A failed lookup/replay (for example a changed source binding)
            # says nothing about the submitted operation's outcome. Keep the
            # original step unfinished and block fresh work, while other
            # retained operations can still reconcile. Do not persist or
            # expose inaccessible historical evidence in the step result.
            failure_log("scenario_recovery_blocked", {
                "kind":"operation_recovery_unavailable",
                "stage":"scenario_recovery",
                "recovery_error":response.get("error") or {"kind":"operation_outcome_unavailable"},
            },method=step.action,correlation=operation_id(run_id,step.id))
            return "operation_recovery_unavailable"
        if response.get("error",{}).get("kind")=="scenario_wait_cancelled":
            reason="cancel_requested"
        scope=step.scope.model_dump() if step.scope else None
        identity=None
        if step.scope:
            peer=isinstance(step.scope,Scope)
            key=encode([step.scope.network,step.scope.account,step.scope.target if peer else None])
            identity=self.core.journal.recorded_identity(key,account_only=not peer)
        record={"id":step.id,"action":step.action,"scope":scope,
                "started_at":stamp,"completed_at":now(),
                "attempt_duration_ms":round(1000*(asyncio.get_running_loop().time()-start)),
                "identity":identity,"identity_basis":"historical" if identity else "unavailable","response":response}
        if structured:
            record["phase"]=step.phase
        if step.parallel_group is not None:
            record["parallel_group"]=step.parallel_group
        if step.parallel_lane is not None:
            record["parallel_lane"]=step.parallel_lane
        if reason is not None:
            record["disposition"]="skipped"
        elif step.expect_error is not None:
            record["expectation"]={"expected_error":step.expect_error.model_dump(exclude_none=True),
                                   "matched":step.expect_error.matches(response)}
        self.store.finish_step(run_id,position,record,"running")
        return record

    async def execute_step(self, run_id, step, args, stamp, *, cancellable=True):
        if step.action == "fixture":
            return {"ok": True, "result": Fixture.model_validate(args).value}
        if step.action == "assert":
            req = Assertion.model_validate(args)
            return req.compare(req.actual)
        self.core.authority.check(step.scope, "scenario_run")
        self.core.authority.check(step.scope, step.action)
        if step.action == "backend_assert":
            return await assert_backend(self.core, step.scope, args)
        scope = step.scope.model_dump()
        if step.action in ("checkpoint","account_checkpoint"):
            return await self.core.observations.checkpoint(step.scope)
        if step.action in ("wait_event","account_wait_event"):
            return await self.cancellable_wait(run_id,
                self.core.observations.wait(step.scope,wait_args(args),stamp=stamp),cancellable)
        payload = {**scope, **args}
        if step.action=="bot_actor_updates_capture" and args.get("wait_match") is not None:
            return await self.cancellable_wait(run_id,
                self.core.dispatch(step.action,payload,scenario_run_id=run_id,scenario_step_stamp=stamp),
                cancellable)
        if step.action == "download_media":
            # Durable assertion evidence needs the hash and byte count, not
            # another copy of the attachment in the scenario journal.
            payload["include_content"] = False
        if step.action in DURABLE_OPERATIONS:
            payload["operation_id"] = operation_id(run_id, step.id)
        return await self.core.dispatch(step.action, payload, scenario_run_id=run_id)

    async def cancellable_wait(self,run_id,observation,cancellable):
        signal=self.cancel_signals.get(run_id) if cancellable else None
        if signal is None:
            return await observation
        waiting=asyncio.create_task(observation)
        cancelled=asyncio.create_task(signal.wait())
        try:
            done,_=await asyncio.wait((waiting,cancelled),return_when=asyncio.FIRST_COMPLETED)
            if waiting in done:
                return waiting.result()
            return {"ok":False,"error":{"kind":"scenario_wait_cancelled"}}
        finally:
            for task in (waiting,cancelled):
                if not task.done():
                    task.cancel()
            await asyncio.gather(waiting,cancelled,return_exceptions=True)

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
