# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Small guided value editor for the existing typed operator contracts.

The models remain the validator and authority; JSON is an optional advanced
entry path, not a prerequisite for predicates, scenario steps or native content.
"""
import json
import math

from .terminal import Back
from .presentation import scalar


class GuidedValues:
    def __init__(self, terminal, schema=None, *, references=(), artifact=None):
        self.t = terminal
        self.root = schema or {}
        self.references = list(references)
        self.artifact = artifact

    def resolve(self, schema):
        while "$ref" in schema:
            path = schema["$ref"]
            if not path.startswith("#/"):
                raise ValueError("Unsupported schema reference")
            value = self.root
            for part in path[2:].split("/"):
                value = value[part.replace("~1","/").replace("~0","~")]
            schema = value
        return schema

    @staticmethod
    def label(schema):
        props = schema.get("properties", {})
        for key in ("kind", "op", "type"):
            if "const" in props.get(key, {}):
                return str(props[key]["const"])
        return str(schema.get("title", schema.get("type", "Value")))

    @staticmethod
    def number(raw):
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError("Enter a finite number.")
        return value

    @staticmethod
    def json_value(raw):
        try:
            value = json.loads(raw)
            json.dumps(value, allow_nan=False)
            return value
        except ValueError:
            raise ValueError("Enter a valid finite JSON value.") from None

    def path(self, title="Value path"):
        result = []
        while True:
            action = self.t.choice(["Object field", "Array index", "Finish path"], prompt=title)
            if action == 2:
                return result
            if action == 0:
                result.append(self.t.ask("Field name"))
            else:
                def index(raw):
                    value = int(raw)
                    if value < 0:
                        raise ValueError("Array index must be non-negative.")
                    return value
                result.append(self.t.ask("Array index", index))

    def value(self, schema, title, *, allow_ref=True):
        t = self.t
        schema = self.resolve(schema)
        if "const" in schema:
            return schema["const"]
        if allow_ref and self.references:
            action = t.choice(["Enter value", "Use result of earlier step"], prompt=title)
            if action == 1:
                step = self.references[t.choice(self.references, prompt="Earlier step")]
                return {"$ref":step,"path":self.path("Path in step response (empty selects whole response)")}
        if schema.get("writeOnly") and schema.get("type") == "string":
            return t.secret(title + " (hidden)")
        if self.artifact and schema.get("title") == "ArtifactRef":
            if t.choice(["Stage local file", "Enter existing artifact reference"], prompt=title) == 0:
                return self.artifact(t.ask("Local file path"))
        if "enum" in schema:
            values = schema["enum"]
            return values[t.choice([scalar(v) if not isinstance(v, (dict, list)) else json.dumps(v, ensure_ascii=False) for v in values], prompt=title)]
        alternatives = schema.get("oneOf") or schema.get("anyOf")
        if alternatives:
            choices = [self.resolve(item) for item in alternatives]
            selected = choices[t.choice([self.label(item) for item in choices], prompt=title)]
            return self.value(selected, title, allow_ref=False)
        kind = schema.get("type")
        if kind == "null":
            return None
        if kind == "boolean":
            return t.choice(["True", "False"], prompt=title) == 0
        if kind == "integer":
            return t.ask(title, int)
        if kind == "number":
            return t.ask(title, self.number)
        if kind == "string":
            return t.ask(title, allow_empty=not schema.get("minLength"), cancel=False)
        if kind == "array":
            values = []
            while True:
                minimum = schema.get("minItems", 0)
                if len(values) >= minimum:
                    if t.choice(["Add item", "Finish list"], prompt=f"{title} ({len(values)} items)") == 1:
                        return values
                values.append(self.value(schema.get("items", {}), f"{title} item {len(values) + 1}"))
        if kind == "object":
            props = schema.get("properties", {})
            result = {}
            for name in schema.get("required", []):
                result[name] = self.value(props[name], name)
            remaining = [key for key in props if key not in result]
            additional = schema.get("additionalProperties", True)
            while True:
                choices = remaining + (["Add custom field"] if additional is not False else []) + ["Finish object"]
                action = t.choice(choices, prompt=title) if len(choices) > 1 else len(choices) - 1
                if action == len(choices) - 1:
                    return result
                if action == len(remaining):
                    key = t.ask("Field name")
                    result[key] = self.value(additional if isinstance(additional, dict) else {}, key)
                else:
                    key = remaining.pop(action)
                    result[key] = self.value(props[key], key)
        choices = ["Text", "Integer", "Number", "Boolean", "Null", "Object", "List", "Advanced JSON value"]
        index = t.choice(choices, prompt=title)
        if index == 7:
            return t.ask(title, self.json_value)
        return self.value({"type":("string","integer","number","boolean","null","object","array")[index]},
                          title, allow_ref=False)

    def fields(self, names, required, initial=None, *, title="Fields"):
        """Edit optional and required fields from a model schema."""
        props = self.root["properties"]
        result = dict(initial or {})
        for name in names:
            if name in required and name not in result:
                result[name] = self.value(props[name], name)
        while True:
            remaining = [name for name in names if name not in result]
            if not remaining:
                return result
            selected = self.t.choice([*remaining, "Finish"], prompt=title)
            if selected == len(remaining):
                return result
            name = remaining[selected]
            result[name] = self.value(props[name], name)
