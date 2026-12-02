# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Declarative JSON predicates shared by assertions and event observation."""
from __future__ import annotations

import json
from fnmatch import fnmatchcase
from typing import Annotated, Literal

from pydantic import Field, JsonValue, field_validator, model_validator

from .config import StrictModel
from .values import MISSING, same_json, select_path


JsonPath = list[str | Annotated[int, Field(ge=0)]]


class FieldPredicate(StrictModel):
    path: JsonPath = Field(default_factory=list)


class ValuePredicate(FieldPredicate):
    op: Literal["equals", "contains"]
    value: JsonValue

    @field_validator("value")
    @classmethod
    def finite_json(cls, value):
        json.dumps(value, allow_nan=False)
        return value


class ExistsPredicate(FieldPredicate):
    op: Literal["exists"]


class TypePredicate(FieldPredicate):
    op: Literal["type"]
    value: Literal["null", "boolean", "integer", "number", "string", "array", "object"]


class GlobPredicate(FieldPredicate):
    op: Literal["glob"]
    pattern: str


class NumberPredicate(FieldPredicate):
    op: Literal["gt", "gte", "lt", "lte"]
    value: int | Annotated[float, Field(allow_inf_nan=False)]


class CompositePredicate(StrictModel):
    op: Literal["all", "any"]
    conditions: list[Predicate] = Field(min_length=1)


class NotPredicate(StrictModel):
    op: Literal["not"]
    condition: Predicate


Predicate = Annotated[
    ValuePredicate | ExistsPredicate | TypePredicate | GlobPredicate | NumberPredicate |
    CompositePredicate | NotPredicate,
    Field(discriminator="op"),
]
CompositePredicate.model_rebuild()
NotPredicate.model_rebuild()


def evaluate(predicate, document):
    """Evaluate data only; no executable expression, coercion, or source access."""
    if isinstance(predicate, CompositePredicate):
        results = (evaluate(child, document) for child in predicate.conditions)
        return all(results) if predicate.op == "all" else any(results)
    if isinstance(predicate, NotPredicate):
        return not evaluate(predicate.condition, document)
    actual = select_path(document, predicate.path)
    if isinstance(predicate, ExistsPredicate):
        return actual is not MISSING
    if actual is MISSING:
        return False
    if isinstance(predicate, ValuePredicate):
        if predicate.op == "equals":
            return same_json(actual, predicate.value)
        if type(actual) is str:
            return type(predicate.value) is str and predicate.value in actual
        if type(actual) is list:
            return any(same_json(item, predicate.value) for item in actual)
        return type(actual) is dict and type(predicate.value) is str and predicate.value in actual
    if isinstance(predicate, TypePredicate):
        expected = {
            "null": (type(None),), "boolean": (bool,), "integer": (int,),
            "number": (int, float), "string": (str,), "array": (list,), "object": (dict,),
        }[predicate.value]
        return type(actual) in expected
    if isinstance(predicate, GlobPredicate):
        return type(actual) is str and fnmatchcase(actual, predicate.pattern)
    if isinstance(predicate, NumberPredicate):
        if type(actual) not in (int, float):
            return False
        if predicate.op == "gt":
            return actual > predicate.value
        if predicate.op == "gte":
            return actual >= predicate.value
        if predicate.op == "lt":
            return actual < predicate.value
        return actual <= predicate.value
    raise TypeError("unknown predicate")


def matches_fields(document, fields):
    return all(same_json(select_path(document, [key]), expected) for key, expected in fields.items())


class Comparison(StrictModel):
    equals: JsonValue = None
    predicate: Predicate | None = None

    @model_validator(mode="after")
    def comparison(self):
        provided = self.model_fields_set & {"equals", "predicate"}
        if len(provided) != 1 or ("predicate" in provided and self.predicate is None):
            raise ValueError("provide exactly one comparison")
        json.dumps(self.equals, allow_nan=False)
        return self

    def compare(self, actual):
        if self.predicate is None:
            passed = same_json(actual, self.equals)
            result = {"actual": actual, "expected": self.equals}
        else:
            passed = evaluate(self.predicate, actual)
            result = {"actual": actual, "predicate": self.predicate.model_dump(mode="json")}
        response = {"ok": passed, "result": result}
        if not passed:
            response["error"] = {"kind": "assertion_failed"}
        return response


class Assertion(Comparison):
    actual: JsonValue

    @field_validator("actual")
    @classmethod
    def finite_actual(cls, value):
        json.dumps(value, allow_nan=False)
        return value
