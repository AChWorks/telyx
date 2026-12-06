# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Explicit presentation of authorized scenario evidence, not execution intent."""
from collections import Counter
import re
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .bot_api import redact, redact_json
from .config import StrictModel
from .models import DURABLE_OPERATIONS
from .values import encode, same_json


class ScenarioResultView(StrictModel):
    mode: Literal["full", "summary", "selected"]
    step_ids: list[Annotated[str, Field(min_length=1)]] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_selection(self):
        if (self.mode == "selected") != bool(self.step_ids):
            raise ValueError("selected mode requires step IDs; other modes do not select steps")
        return self


class ScenarioViewRequest(StrictModel):
    result_view: ScenarioResultView | None = Field(default=None, description=(
        "Optional response only: full (default), summary (counts and all failure/unfinished diagnostics), "
        "or selected (summary plus exact requested step_ids). Does not change the run or its evidence."))


def scenario_step_failed(record):
    """Whether a completed step is a failure, including negative-test expectations."""
    return record.get("disposition") != "skipped" and not record.get("expectation", {}).get(
        "matched", bool(record["response"].get("ok")))


STEP_STATES = ("passed", "failed", "skipped", "unfinished")
UNSETTLED = ("pending", "outcome_unknown", "local_effect_unknown")


def step_state(record):
    if record["response"] is None:
        return "unfinished"
    if record.get("disposition") == "skipped":
        return "skipped"
    return "failed" if scenario_step_failed(record) else "passed"


def step_diagnostic(record, state):
    response = record["response"]
    if state not in ("failed", "unfinished") and (
            response is None or response.get("outcome") not in UNSETTLED):
        return None
    result = {key: record[key] for key in (
        "id", "action", "scope", "phase", "parallel_group", "parallel_lane",
        "disposition", "operation_id", "expectation",
    ) if key in record}
    result["state"] = state
    if response is not None:
        result.update({key: response[key] for key in ("error", "outcome", "operation_id") if key in response})
    return result


def scenario_result_view(result, view):
    """Project an already authorized, complete snapshot.

    Select on the original IDs (redaction can collapse distinct strings),
    but return only data redacted with the context of the *entire* snapshot.
    No mutation, new lookup, execution, or alternate retained representation.
    """
    if view is None or view.mode == "full":
        return redact_json(result)
    if view.mode == "selected":
        positions = {record["id"]: index for index, record in enumerate(result["steps"])}
        # Keep the request IDs in the same redaction context as the retained
        # evidence, including contextual credentials outside selected steps.
        # Redact request-only contexts first so a request cannot alter the
        # redacted contents of an actual retained record.
        safe = redact_json({"snapshot": result, "step_ids": redact_json(view.step_ids)})
        projected = safe["snapshot"]
    else:
        projected = redact_json(result)
    steps = projected.pop("steps")
    counts = dict.fromkeys(STEP_STATES, 0)
    diagnostics = []
    for record in steps:
        state = step_state(record)
        counts[state] += 1
        diagnostic = step_diagnostic(record, state)
        if diagnostic is not None:
            diagnostics.append(diagnostic)
    projected.update(result_view=view.mode, step_counts=counts, diagnostics=diagnostics)
    if view.mode == "selected":
        selected = []
        for original, safe_id in zip(view.step_ids, safe["step_ids"]):
            position = positions.get(original)
            selected.append({
                "step_id": steps[position]["id"] if position is not None else safe_id,
                "availability": "retained" if position is not None else "not_recorded",
                "record": steps[position] if position is not None else None,
            })
        projected["selected_steps"] = selected
    return projected


def verify_scenario_view(payload, value):
    """Verify the requested presentation before a transport accepts evidence.

    The caller handles run ID/status and error-only/unknown envelopes. This
    checks only the new response contract, preserving legacy full results.
    """
    raw = payload.get("result_view")
    mode = raw.get("mode") if isinstance(raw, dict) else "full"
    if mode in (None, "full"):
        if any(key in value for key in ("result_view", "step_counts", "diagnostics", "selected_steps")):
            raise ValueError("scenario_result_view_mismatch")
        return
    if value.get("status") == "outcome_unknown" and not any(
            key in value for key in ("steps", "result_view", "step_counts", "diagnostics", "selected_steps")):
        return  # no actual retained evidence is available to project
    if value.get("result_view") != mode or mode not in ("summary", "selected") or "steps" in value:
        raise ValueError("scenario_result_view_mismatch")
    counts = value.get("step_counts")
    diagnostics = value.get("diagnostics")
    if (not isinstance(counts, dict) or set(counts) != set(STEP_STATES)
            or any(type(n) is not int or n < 0 for n in counts.values())
            or not isinstance(diagnostics, list)):
        raise ValueError("scenario_result_diagnostics_mismatch")
    from .scenario import operation_id
    diagnostic_counts = dict.fromkeys(STEP_STATES, 0)
    visible_diagnostics = {}
    operation_diagnostics = {}
    for item in diagnostics:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                or not isinstance(item.get("action"), str) or item.get("state") not in STEP_STATES
                or (item["state"] not in ("failed", "unfinished") and item.get("outcome") not in UNSETTLED)
                or ("operation_id" in item and not isinstance(item["operation_id"], str))
                or ("error" in item and (not isinstance(item["error"], dict)
                    or not isinstance(item["error"].get("kind"), str)))
                or ("expectation" in item and (not isinstance(item["expectation"], dict)
                    or type(item["expectation"].get("matched")) is not bool))):
            raise ValueError("scenario_result_diagnostics_mismatch")
        state = item["state"]
        expectation = item.get("expectation")
        if expectation is not None and (
                state not in ("passed", "failed") or expectation["matched"] != (state == "passed")):
            raise ValueError("scenario_result_diagnostics_mismatch")
        # An unfinished durable step always has its derived recovery locator,
        # even when submission is not proven. Completed pre-submission
        # failures and non-durable steps need not have a durable locator.
        locator = item.get("operation_id")
        if item["action"] in DURABLE_OPERATIONS and (
                state == "unfinished" or "outcome" in item) and not isinstance(locator, str):
            raise ValueError("scenario_result_diagnostics_mismatch")
        # operation_id() derives scenario: + a SHA256 hexdigest. Even
        # without the original step ID, reject impossible recovery locators.
        # A valid format alone cannot establish exact hash correlation.
        if locator is not None and not re.fullmatch(r"scenario:[0-9a-f]{64}", locator):
            raise ValueError("scenario_result_diagnostics_mismatch")
        # Only provably identical step identities are unique here. Different
        # original IDs can collapse to the same redacted display ID.
        if "[redacted bot token]" not in item["id"]:
            if item["id"] in visible_diagnostics or (
                    locator is not None and locator != operation_id(payload["run_id"], item["id"])):
                raise ValueError("scenario_result_diagnostics_mismatch")
            visible_diagnostics[item["id"]] = item
        if locator is not None:
            if locator in operation_diagnostics:
                raise ValueError("scenario_result_diagnostics_mismatch")
            operation_diagnostics[locator] = item
        diagnostic_counts[state] += 1
    if (any(diagnostic_counts[state] > counts[state] for state in STEP_STATES)
            or any(diagnostic_counts[state] != counts[state] for state in ("failed", "unfinished"))):
        raise ValueError("scenario_result_diagnostics_mismatch")
    if value.get("status") == "passed" and (counts["failed"] or counts["unfinished"] or diagnostics):
        raise ValueError("scenario_result_diagnostics_mismatch")
    if mode == "summary":
        if "selected_steps" in value:
            raise ValueError("scenario_result_selection_mismatch")
        return
    requested = raw.get("step_ids")
    selected = value.get("selected_steps")
    if not isinstance(requested, list) or not isinstance(selected, list) or len(requested) != len(selected):
        raise ValueError("scenario_result_selection_mismatch")
    # Count the union of diagnostics and distinct selected records, not
    # every repeated request. Consume exact diagnostic multiplicities so two
    # redaction-colliding selected records cannot share a single diagnosis.
    accounted = diagnostic_counts.copy()
    remaining = Counter(encode(item) for item in diagnostics)
    selections = {}
    for step_id, item in zip(requested, selected):
        if (not isinstance(step_id, str) or not isinstance(item, dict)
                or set(item) != {"step_id", "availability", "record"}
                or item["step_id"] not in (step_id, redact(step_id))):
            raise ValueError("scenario_result_selection_mismatch")
        if step_id in selections:
            if not same_json(selections[step_id], item):
                raise ValueError("scenario_result_selection_mismatch")
            continue
        selections[step_id] = item
        record = item["record"]
        expected_id = operation_id(payload["run_id"], step_id)
        known_diagnostic = (visible_diagnostics.get(step_id)
                            or operation_diagnostics.get(expected_id))
        if item["availability"] == "not_recorded":
            if record is not None or known_diagnostic is not None:
                raise ValueError("scenario_result_selection_mismatch")
        else:
            if (item["availability"] != "retained" or not isinstance(record, dict)
                    or record.get("id") != item["step_id"] or not isinstance(record.get("action"), str)
                    or "response" not in record or (record["response"] is not None and (
                        not isinstance(record["response"], dict) or type(record["response"].get("ok")) is not bool))
                    or ("expectation" in record and (not isinstance(record["expectation"], dict)
                        or type(record["expectation"].get("matched")) is not bool))):
                raise ValueError("scenario_result_selection_mismatch")
            response = record["response"] or {}
            if any("operation_id" in part and part["operation_id"] != expected_id
                   for part in (record, response)):
                raise ValueError("scenario_result_selection_mismatch")
            state = step_state(record)
            if record["action"] in DURABLE_OPERATIONS and (
                    (state == "unfinished" and record.get("operation_id") != expected_id)
                    or (("outcome" in response or response.get("ok") is True)
                        and response.get("operation_id") != expected_id)):
                raise ValueError("scenario_result_selection_mismatch")
            diagnostic = step_diagnostic(record, state)
            if known_diagnostic is not None and not same_json(known_diagnostic, diagnostic):
                raise ValueError("scenario_result_selection_mismatch")
            if diagnostic is None:
                accounted[state] += 1
            else:
                key = encode(diagnostic)
                if not remaining[key]:
                    raise ValueError("scenario_result_selection_mismatch")
                remaining[key] -= 1
            if accounted[state] > counts[state]:
                raise ValueError("scenario_result_selection_mismatch")
