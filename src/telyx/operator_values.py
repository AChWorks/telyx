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
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .bot_api import redact_json
from .config import TelyxError
from .terminal import Back
from .presentation import describe, scalar


@dataclass(frozen=True)
class LocalArtifact:
    """Private draft value; never serialized to Core or a saved scenario."""
    path: Path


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
        return str(schema.get("title", {"string":"Text", "integer":"Whole number", "number":"Number",
                                       "boolean":"True / false", "null":"Explicit null", "array":"List",
                                       "object":"Object"}.get(schema.get("type"), "Value")))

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

    @staticmethod
    def field_label(name):
        return name.replace("_", " ").capitalize() + f" ({name})"

    @staticmethod
    def media_fields(props):
        return {"filename", "content_base64", "artifact"} <= props.keys()

    @staticmethod
    def bounded(raw, convert, schema):
        try:
            value = convert(raw)
        except ValueError:
            raise ValueError("Enter a whole number." if convert is int else "Enter a finite number.") from None
        for key, valid, phrase in (
            ("minimum", lambda bound: value >= bound, "at least"),
            ("exclusiveMinimum", lambda bound: value > bound, "greater than"),
            ("maximum", lambda bound: value <= bound, "at most"),
            ("exclusiveMaximum", lambda bound: value < bound, "less than"),
        ):
            if key in schema and not valid(schema[key]):
                raise ValueError(f"Enter a value {phrase} {schema[key]}.")
        return value

    @staticmethod
    def text_value(raw, schema):
        for key, valid, phrase in (
            ("minLength", lambda bound: len(raw) >= bound, "at least"),
            ("maxLength", lambda bound: len(raw) <= bound, "at most"),
        ):
            if key in schema and not valid(schema[key]):
                raise ValueError(f"Enter {phrase} {schema[key]} characters.")
        return raw

    def hint(self, schema):
        lines = []
        if schema.get("description"):
            lines.append((schema["description"], "muted"))
        if "default" in schema and not schema.get("writeOnly"):
            default = schema["default"]
            if default is None or type(default) in (bool, int, float):
                lines.append(("Default if omitted: " + scalar(default), "muted"))
            elif isinstance(default, str) and default == "":
                lines.append(("Default if omitted: empty text", "muted"))
            elif isinstance(default, str):
                lines.append(("Default if omitted: " + scalar(redact_json(default)), "muted"))
        self.t.guidance("Field guidance", lines)

    @staticmethod
    def local_path(raw):
        try:
            return Path(raw).expanduser()
        except (RuntimeError, OSError, ValueError):
            raise ValueError("Could not resolve the local file path. Check the home directory or enter an explicit path.") from None

    def local_artifact(self):
        return LocalArtifact(self.t.ask("Local file path", self.local_path))

    def resolve_artifacts(self, draft):
        """Resolve local sources only after all enclosing route fields are final."""
        def resolve(value):
            if isinstance(value, LocalArtifact):
                return self.artifact(value.path, draft)
            if isinstance(value, dict):
                return {key: resolve(item) for key, item in value.items()}
            if isinstance(value, list):
                return [resolve(item) for item in value]
            return value
        return resolve(draft)

    def diagnostic(self, exc=None):
        lines = [(line, "error") for line in describe({"ok": False, "error": exc.details})] if exc else [
            ("Local file staging did not complete. Check the selected path, source and route.", "error")]
        lines.append(("Review or edit the entered fields; nothing was submitted to Telegram.", "warning"))
        self.t.diagnostic("Correct the draft", lines)

    def file_source(self, props, *, choice=None):
        """Select one source; keep local paths in the private editable draft."""
        choices = (["local"] if self.artifact else []) + ["artifact", "inline"]
        labels = {"local": "Local file (infer name; stage on Finish)",
                  "artifact": "Existing artifact reference", "inline": "Inline base64 (advanced)"}
        while True:
            if choice is None:
                choice = choices[self.t.choice([labels[key] for key in choices], prompt="Media source")]
            if choice != "local":
                break
            try:
                source = self.local_artifact()
                inferred = source.path.name
                filename = self.t.ask(f"Filename [{inferred}]", lambda raw: self.text_value(raw or inferred, props["filename"]),
                                      allow_empty=True, empty_label="inferred filename")
            except Back:
                choice = None
                continue
            return {"filename": filename, "artifact": source}
        field = "artifact" if choice == "artifact" else "content_base64"
        # The source is explicit, not an optional null/alternative submenu.
        alternatives = self.resolve(props[field]).get("anyOf", ())
        schema = next((item for item in alternatives if item.get("type") != "null"), props[field])
        value = self.value(schema, labels[choice], allow_stage=False)
        filename = self.value(props["filename"], "Filename")
        return {field: value, "filename": filename}

    def bot_media_source(self, schema):
        props = schema["properties"]
        options = [("file_id", "Provider file ID"), ("url", "HTTP(S) URL")]
        if self.artifact:
            options.append(("local", "Local file (infer name; stage on Finish)"))
        options.extend((("artifact", "Existing artifact reference"), ("inline", "Inline base64 (advanced)")))
        choice = options[self.t.choice([label for _, label in options], prompt="Media source")][0]
        if choice == "file_id":
            field = next(item for item in props["file_id"]["anyOf"] if item.get("type") != "null")
            return {"file_id": self.value(field, "Provider file ID")}
        if choice == "url":
            def http_url(value):
                try:
                    parsed = urlsplit(value)
                    if parsed.scheme not in ("http", "https") or not parsed.hostname:
                        raise ValueError()
                except ValueError:
                    raise ValueError("Enter an HTTP(S) URL.") from None
                return value
            if self.references:
                field = next(item for item in props["url"]["anyOf"] if item.get("type") != "null")
                return {"url": self.value(field, "HTTP(S) URL")}
            return {"url": self.t.ask("HTTP(S) URL", http_url)}
        upload = next(item for item in props["upload"]["anyOf"] if item.get("type") != "null")
        return {"upload": self.file_source(self.resolve(upload)["properties"], choice=choice)}

    def value(self, schema, title, *, allow_ref=True, allow_stage=True):
        t = self.t
        schema = self.resolve(schema)
        if "const" in schema:
            return schema["const"]
        if allow_ref and self.references:
            action = t.choice(["Enter value", "Use result of earlier step"], prompt=title)
            if action == 1:
                step = self.references[t.choice(self.references, prompt="Earlier step")]
                return {"$ref":step,"path":self.path("Path in step response (empty selects whole response)")}
        self.hint(schema)
        if schema.get("writeOnly") and schema.get("type") == "string":
            return t.secret(title + " (hidden)")
        if schema.get("title") == "BotMediaSource":
            return self.bot_media_source(schema)
        if allow_stage and self.artifact and schema.get("title") == "ArtifactRef":
            while t.choice(["Local file (stage when form is finished)", "Enter existing artifact reference"], prompt=title) == 0:
                try:
                    return self.local_artifact()
                except Back:
                    continue
        if "enum" in schema:
            values = schema["enum"]
            return values[t.choice([scalar(v) if not isinstance(v, (dict, list)) else json.dumps(v, ensure_ascii=False) for v in values], prompt=title)]
        alternatives = schema.get("oneOf") or schema.get("anyOf")
        if alternatives:
            choices = [self.resolve(item) for item in alternatives]
            selected = choices[t.choice([self.label(item) for item in choices], prompt=title)]
            return self.value(selected, title, allow_ref=False, allow_stage=allow_stage)
        kind = schema.get("type")
        if kind == "null":
            return None
        if kind == "boolean":
            return t.choice(["True", "False"], prompt=title) == 0
        if kind == "integer":
            return t.ask(title, lambda raw: self.bounded(raw, int, schema))
        if kind == "number":
            return t.ask(title, lambda raw: self.bounded(raw, self.number, schema))
        if kind == "string":
            return t.ask(title, lambda raw: self.text_value(raw, schema),
                         allow_empty=not schema.get("minLength"), cancel=False)
        if kind == "array":
            values = []
            while True:
                minimum = schema.get("minItems", 0)
                if len(values) >= minimum:
                    if t.choice(["Add item", "Finish list"], prompt=f"{title} ({len(values)} items)") == 1:
                        return values
                try:
                    values.append(self.value(schema.get("items", {}), f"{title} item {len(values) + 1}"))
                except Back:
                    if len(values) < minimum:
                        raise
        if kind == "object":
            props = schema.get("properties", {})
            if schema.get("additionalProperties") is False:
                return self.fields(list(props), set(schema.get("required", [])), title=title,
                                   props=props, nested=True)
            result = {}
            for name in schema.get("required", []):
                result[name] = self.value(props[name], self.field_label(name))
            additional = schema.get("additionalProperties", True)
            while True:
                remaining = [key for key in props if key not in result]
                choices = [self.field_label(key) for key in remaining] + ["Add custom field", "Finish object"]
                if result:
                    choices.append("Review / edit entered fields")
                action = t.choice(choices, prompt=title)
                if action == len(remaining) + 1:
                    return result
                if action == len(remaining) + 2:
                    self.review(result, props, set(schema.get("required", [])), set(),
                                additional=additional)
                elif action == len(remaining):
                    key = t.ask("Field name")
                    result[key] = self.value(props.get(key, additional if isinstance(additional, dict) else {}), key)
                else:
                    key = remaining[action]
                    try:
                        result[key] = self.value(props[key], self.field_label(key))
                    except Back:
                        pass
        choices = ["Text", "Integer", "Number", "Boolean", "Null", "Object", "List", "Advanced JSON value"]
        index = t.choice(choices, prompt=title)
        if index == 7:
            return t.ask(title, self.json_value)
        return self.value({"type":("string","integer","number","boolean","null","object","array")[index]},
                          title, allow_ref=False)

    def preview(self, key, value, schema):
        schema = self.resolve(schema)
        if (schema.get("writeOnly") or any(part in key.lower() for part in
                ("password", "secret", "token", "api_hash", "content_base64", "invite_hash", "invite_slug"))):
            return "entered (hidden)"
        if isinstance(value, LocalArtifact):
            return "Local file selected (not yet staged)"
        if isinstance(value, (dict, list)):
            return f"{len(value)} {'fields' if isinstance(value, dict) else 'items'} entered"
        text = scalar(redact_json(value))
        return text if len(text) <= 64 else text[:61] + "..."

    def review(self, result, props, required, locked, *, media=False, additional=None):
        """Edit a copy of a field; Back preserves the previous value."""
        editable = [key for key in result if key not in locked and
                    (not media or key not in ("artifact", "content_base64"))]
        labels = [f"{self.field_label(key)}: {self.preview(key, result[key], props.get(key, {}))}" for key in editable]
        if media:
            labels.append("Change media source")
        if not labels:
            return
        try:
            action = self.t.choice(labels, back="Return to form", prompt="Review / edit entered fields")
            if action == len(editable):
                # Commit the selection only after its source fields are entered.
                selected = self.file_source(props)
                for key in ("artifact", "content_base64"):
                    result.pop(key, None)
                result.update(selected)
                return
            key = editable[action]
            choices = ["Edit value"] + (["Remove field (use default / omit)"] if key not in required else [])
            if self.t.choice(choices, back="Keep value", prompt=self.field_label(key)) == 0:
                result[key] = self.value(props.get(key, additional if isinstance(additional, dict) else {}),
                                         self.field_label(key))
            else:
                result.pop(key)
        except Back:
            pass
        except TelyxError as exc:
            self.diagnostic(exc)

    def fields(self, names, required, initial=None, *, title="Fields", props=None,
               nested=False, validate=None):
        """Collect, review, and validate values without discarding the draft on errors."""
        props = self.root["properties"] if props is None else props
        required = set(required)
        result = dict(initial or {})
        locked = set(result)
        media = self.media_fields(props) and {"filename", "content_base64", "artifact"} <= set(names)
        if media and not {"artifact", "content_base64"} & result.keys():
            result.update(self.file_source(props))
        for name in names:
            if name in required and name not in result:
                result[name] = self.value(props[name], self.field_label(name))
        while True:
            remaining = [name for name in names if name not in result and
                         (not media or name not in ("artifact", "content_base64"))]
            editable = bool(set(result) - locked) or media
            if not remaining and (not editable or (nested and not (set(result) - required - locked))):
                selected = 0
            else:
                labels = [self.field_label(name) for name in remaining] + ["Finish"]
                if editable:
                    labels.append("Review / edit entered fields")
                selected = self.t.choice(labels, back="Cancel form", prompt=title)
            if selected == len(remaining):
                if nested:
                    return result
                try:
                    resolved = self.resolve_artifacts(result) if self.artifact else result
                    if validate is not None:
                        validate(resolved)
                    return resolved
                except (TelyxError, Back) as exc:
                    self.diagnostic(exc if isinstance(exc, TelyxError) else None)
                    if editable:
                        self.review(result, props, required, locked, media=media)
                    elif not remaining:
                        raise Back() from None
                    continue
            if selected == len(remaining) + 1:
                self.review(result, props, required, locked, media=media)
                continue
            name = remaining[selected]
            try:
                result[name] = self.value(props[name], self.field_label(name))
            except Back:
                continue
            except TelyxError as exc:
                self.diagnostic(exc)
