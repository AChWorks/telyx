# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Guided bot settings over the existing typed, scoped Core contracts."""
from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from .bot_settings import BotCommand, Features, SETTINGS, public_certificate, normalize_value
from .config import TelyxError
from .operator_credentials import CredentialFiles, secret_entry
from .terminal import Back
from .presentation import detail_lines

LABELS = {
    "name": "Name",
    "description": "Description",
    "short_description": "Short description",
    "commands": "Commands",
    "menu_button": "Menu Button & Mini App",
    "features": "Bot Features",
    "admin_rights": "Default Admin Rights",
    "profile_photo": "Profile Photo",
    "webhook": "Webhook",
}
AUDIENCES = {
    "default": "Default",
    "all_private_chats": "All private chats",
    "all_group_chats": "All group chats",
    "all_chat_administrators": "All chat administrators",
    "account_chat": "Selected account's private chat",
}


def optional_int(raw, minimum=None):
    if not raw:
        return None
    try:
        number = int(raw)
    except ValueError:
        raise ValueError("Enter a whole number or leave blank.") from None
    if minimum is not None and number < minimum:
        raise ValueError(f"Enter a number of at least {minimum}.")
    return number


def command_list(raw):
    try:
        value = json.loads(raw)
        if not isinstance(value, list):
            raise ValueError()
        return [BotCommand.model_validate(item).model_dump() for item in value]
    except ValueError:
        raise ValueError("Enter a JSON array of command/description objects (or [] to clear).") from None


class BotSettingsMenu:
    def __init__(self, operator):
        self.op = operator
        self.t = operator.terminal

    def select(self, *, include_webhook=True):
        names = [name for name in LABELS if include_webhook or name != "webhook"]
        return names[self.t.choice([LABELS[name] for name in names], prompt="Choose bot setting")]

    def selectors(self, setting):
        t = self.t
        result = {}
        allowed = SETTINGS[setting].selectors
        if "language_code" in allowed:
            language = t.ask("Language code (blank for default)", allow_empty=True, cancel=False)
            if language:
                result["language_code"] = language
        if "audience" in allowed:
            choices = list(AUDIENCES) if setting == "commands" else ["default", "account_chat"]
            result["audience"] = choices[t.choice([AUDIENCES[key] for key in choices], prompt="Choose audience")]
        if "for_channels" in allowed:
            result["for_channels"] = t.choice(["Groups", "Channels"], prompt="Suggested default rights for") == 1
        return result

    def read(self, setting, selectors=None):
        result = self.op.call("bot_inspect", {**self.op.scope, "setting": setting, **(selectors or {})})
        if not result.get("ok"):
            self.op.report(result, LABELS[setting])
            raise Back()
        return result["result"]

    def inspect(self):
        choices = ["General overview"] + list(LABELS.values())
        selected = self.t.choice(choices, prompt="Inspect bot")
        if selected == 0:
            self.op.report(self.op.call("bot_inspect", self.op.scope))
            return
        setting = list(LABELS)[selected - 1]
        self.op.report(self.op.call("bot_inspect", {
            **self.op.scope, "setting": setting, **self.selectors(setting),
        }), LABELS[setting])

    def confirm(self, label):
        s = self.op.scope
        # The confirmation prompt retains scope and effect even when a
        # short terminal redraws its menu to fit the available space.
        selected = f"{s['network']} / {s['account']} / {s['target']}"
        return self.t.choice(["Apply change", "Cancel"], prompt=f"{label} [{selected}]") == 0

    def apply(self, setting, value, selectors=None):
        # Reuse the Core's own typed normalization; do not duplicate provider
        # rules or invent limits in the interactive client.
        try:
            value = normalize_value(setting, value)
        except ValueError as exc:
            self.t.line("The selected value is invalid for this setting. Review the fields.", "error")
            if isinstance(exc, ValidationError):
                for issue in exc.errors(include_input=False, include_context=False, include_url=False):
                    field = ".".join(map(str, issue["loc"])) or setting
                    self.t.line(f"{field}: {issue['type']}", "error")
            self.t.pause()
            return
        self.op.perform("bot_configure", {"setting": setting, "value": value, **(selectors or {})})

    def commands(self):
        t = self.t
        action = t.choice(["Build replacement command list", "Enter JSON command list", "Clear commands"])
        if action == 1:
            return t.ask("Commands JSON", command_list)
        if action == 2:
            return []
        value = []
        while True:
            item={"command":t.ask("Command (without slash)"),"description":t.ask("Description")}
            if t.choice(["Ordinary command","Ephemeral command"],prompt="Command delivery")==1:
                item["is_ephemeral"]=True
            value.append(item)
            if t.choice(["Add another command", "Finish command list"]) == 1:
                return value

    def menu_button(self):
        t = self.t
        mode = ("default", "commands", "web_app")[t.choice(["Default", "Commands", "Mini App"], prompt="Menu Button type")]
        value = {"type": mode}
        if mode == "web_app":
            value.update(text=t.ask("Button text"), web_app={"url": t.ask("Mini App URL")})
        return value

    def primitive_patch(self, setting, info):
        current = info["settings"][setting]
        if setting == "features":
            schemas = Features.model_json_schema()["properties"]
            fields = {name: next((item for item in spec.get("anyOf", [spec]) if item.get("type") != "null"), spec)
                      for name, spec in schemas.items()}
            fields.update({name: {"type": "boolean"} for name in info.get("adaptive_boolean_candidates", [])})
        else:
            fields = {name: {"type": "boolean"} for name, value in current.items() if type(value) is bool}
        patch = {}
        while True:
            labels = [f"{name}  |  {patch.get(name, current.get(name, 'not reported'))}" for name in fields]
            other = setting == "admin_rights"
            options = labels + (["Other right (provider field name)"] if other else []) + ["Finish changes"]
            choice = self.t.choice(options, prompt="Select a field to change")
            if choice == len(options) - 1:
                if not patch:
                    raise Back()
                return patch
            if choice == len(fields):
                name = self.t.ask("Right field name")
                schema = {"type": "boolean"}
                fields[name] = schema
            else:
                name = list(fields)[choice]
                schema = fields[name]
            if schema.get("type") == "boolean":
                patch[name] = self.t.choice(["Enabled", "Disabled"], prompt=name) == 0
            elif "enum" in schema:
                options = schema["enum"]
                patch[name] = options[self.t.choice(options, prompt=name)]
            elif schema.get("type") == "integer":
                value = self.t.ask(name, lambda raw: optional_int(raw, schema.get("minimum")))
                if value is not None:
                    patch[name] = value
            else:
                patch[name] = self.t.ask(name, allow_empty=True, cancel=False)

    def profile_photo(self):
        t = self.t
        mode = ("static", "animated", "remove")[t.choice(["Static photo", "Animated photo", "Remove photo"])]
        if mode == "remove":
            if self.confirm("Remove the current bot profile photo?"):
                self.apply("profile_photo", {"type": mode})
            return
        path = Path(t.ask("Local image or video file")).expanduser()
        value = {"type": mode}
        if mode == "animated":
            from .operator import seconds
            timestamp = t.ask("Main frame timestamp in seconds (blank for provider default)",
                              lambda raw: seconds(raw) if raw else None, allow_empty=True, cancel=False)
            if timestamp is not None:
                value["main_frame_timestamp"] = timestamp
        if self.confirm("Upload and set the selected profile photo?"):
            value["artifact"] = self.op.stage_local_file(path)
            self.apply("profile_photo", value)

    def configure(self):
        setting = self.select(include_webhook=False)
        selectors = self.selectors(setting)
        info = self.read(setting, selectors)
        current = info["settings"][setting]
        for line in detail_lines(current, "Current"):
            self.t.line(line, "muted")
        if setting == "profile_photo":
            self.profile_photo()
            return
        if setting == "commands":
            value = self.commands()
        elif setting == "menu_button":
            value = self.menu_button()
        elif setting in ("features", "admin_rights"):
            value = self.primitive_patch(setting, info)
        else:
            value = self.t.ask("New value (blank clears)", allow_empty=True, cancel=False)
        context = []
        if "language_code" in SETTINGS[setting].selectors:
            context.append("language: " + selectors.get("language_code", "default"))
        if "audience" in selectors:
            context.append(AUDIENCES[selectors["audience"]])
        if "for_channels" in selectors:
            context.append("channels" if selectors["for_channels"] else "groups")
        action = "Clear" if value in ("", []) else "Update"
        label = action + " " + LABELS[setting] + (" (" + ", ".join(context) + ")" if context else "")
        if self.confirm(label + "?"):
            self.apply(setting, value, selectors)

    def reference(self, field):
        # References, not credential contents, belong in the private registry.
        baseline = self.op.read_registry()
        scope = dict(self.op.scope)
        try:
            account = baseline[0]["accounts"][scope["account"]]
            target = account["targets"][scope["target"]]
            if account["network"] != scope["network"]:
                raise KeyError()
        except KeyError:
            raise TelyxError("registry_changed") from None
        label = "Bot Token" if field == "token_file" else "Webhook Secret"
        self.t.line(label + ": " + ("configured" if target.get(field) else "not configured"))
        actions = [("enter", "Enter new " + label + " (hidden)")]
        if field == "token_file":
            actions.append(("prepare", "Prepare token storage for a new dedicated bot"))
        actions.extend([("file", "Use existing private file" +
                         (" or destination" if field == "token_file" else "") + " (advanced)"),
                        ("remove", "Remove local reference"), ("keep", "Keep current reference")])
        action = actions[self.t.choice([text for _, text in actions], prompt="Manage private " + label)][0]
        if action == "keep":
            return
        value, path = None, None
        if action == "enter":
            value = secret_entry(self.t, field)
        elif action == "file":
            path = self.op.credential_path(field, allow_destination=field == "token_file")
        if not self.confirm(f"Change local {label.lower()} reference only (existing files and Telegram state are kept)?"):
            return
        allocated = action in ("enter", "prepare")
        if allocated:
            path = CredentialFiles(self.op.state).secret_path(field, value)
        def mutate(data):
            entry = data["accounts"][scope["account"]]["targets"][scope["target"]]
            if path is None:
                entry.pop(field, None)
            else:
                entry[field] = path
        self.op.edit_credential_registry(mutate, baseline=baseline, retained_path=path if allocated else None)

    def webhook(self):
        t = self.t
        action = t.choice(["Inspect Webhook", "Set / Update Webhook", "Remove Webhook",
                           "Delivery Diagnostics", "Private webhook secret reference"])
        if action == 4:
            self.reference("webhook_secret_file")
            return
        self.op.ready()
        if not self.op.scope:
            raise Back()
        info = self.read("webhook")
        current = info["settings"]["webhook"]
        if action in (0, 3):
            self.op.report({"ok": True, "result": info}, "Webhook delivery status" if action == 3 else "Webhook")
            return
        for line in detail_lines(current, "Current webhook"):
            t.line(line, "muted")
        if action == 1:
            value = {"url": t.ask("Webhook endpoint URL (do not include credentials)")}
            t.line("Omitted options follow Telegram's provider defaults or existing selection. Delivery must be checked separately.", "muted")
            if t.choice(["Use provider handling for omitted options", "Configure delivery options"]) == 1:
                count = t.ask("Max connections (blank for provider default)", lambda raw: optional_int(raw, 1), allow_empty=True, cancel=False)
                if count is not None:
                    value["max_connections"] = count
                ip = t.ask("Fixed IP address (blank to omit)", allow_empty=True, cancel=False)
                if ip:
                    value["ip_address"] = ip
                updates = t.choice(["Keep provider update selection", "Provider default update types", "Select update types by name"])
                if updates == 1:
                    value["allowed_updates"] = []
                elif updates == 2:
                    value["allowed_updates"] = t.ask("Comma-separated update types", lambda raw: [x.strip() for x in raw.split(",") if x.strip()])
            data, _ = self.op.read_registry()
            entry = data["accounts"][self.op.scope["account"]]["targets"][self.op.scope["target"]]
            if entry.get("webhook_secret_file"):
                value["use_configured_secret"] = t.choice(["Use configured private secret", "Do not supply a secret"],
                                                            prompt="Webhook secret (previous value is not returned by Telegram)") == 0
            else:
                t.line("No private webhook secret reference is configured.", "muted")
            certificate = None
            if t.choice(["Use normal TLS", "Upload public PEM certificate"]) == 1:
                certificate = Path(t.ask("Public PEM certificate file")).expanduser()
        else:
            value, certificate = {"url": ""}, None
        value["drop_pending_updates"] = t.choice(["Keep pending updates", "Discard pending updates (irreversible)"],
                                                  prompt="Pending update queue") == 1
        label = "Remove the configured webhook?" if action == 2 else "Set/update the webhook endpoint?"
        if value["drop_pending_updates"]:
            label += " This also requests permanent removal of pending updates."
        if self.confirm(label):
            if certificate is not None:
                value["certificate"] = self.op.stage_local_file(certificate, validator=public_certificate)
            self.apply("webhook", value)
