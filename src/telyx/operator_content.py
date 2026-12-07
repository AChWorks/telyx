# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Guided native content and observation over the shared Core."""
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from .message_content import FormattingEntity, validate_text_spans
from .native_payload import ContactPayload, LocationPayload, VenuePayload, LiveLocationPayload, DicePayload
from .predicates import Predicate
from .operator_values import GuidedValues
from .operator import integer, seconds, json_object
from .terminal import Back
from .presentation import detail_lines


class ContentMenu:
    def __init__(self, op):
        self.op, self.t = op, op.terminal

    def entities(self, text):
        t = self.t
        result = []
        schema = TypeAdapter(FormattingEntity).json_schema()
        t.line("Telegram formatting uses UTF-16 offsets and lengths.")
        t.line(f"Text length: {len(text.encode('utf-16-le')) // 2} UTF-16 units.", "muted")
        while True:
            if t.choice(["Add formatting span", "Finish formatting"]) == 1:
                return result
            try:
                value = GuidedValues(t, schema).value(schema, "Formatting entity")
                entity = TypeAdapter(FormattingEntity).validate_python(value)
                validate_text_spans(text, [entity])
                result.append(entity.model_dump())
            except ValueError:
                t.line("Invalid formatting span or fields. Check offset, length and entity type.", "error")

    def text(self):
        t = self.t
        mode = t.choice(["Send formatted text", "Reply with formatted text", "Edit formatted outgoing message"])
        payload = {}
        if mode:
            payload["reply_to" if mode == 1 else "message_id"] = t.ask("Message ID", lambda v: integer(v,1))
        payload["text"] = t.ask("Message text")
        payload["entities"] = self.entities(payload["text"])
        if mode==2:
            self.op.verify_topic_message(payload["message_id"])
        payload.update(self.op.topic_arguments())
        self.op.perform("edit_message" if mode == 2 else "send", payload)

    def payload(self, button=None):
        t = self.t
        models=(ContactPayload,LocationPayload,VenuePayload,LiveLocationPayload,DicePayload)
        kinds=("contact","location","venue","live_location","dice")
        index=(0 if button["kind"]=="ButtonTypeRequestPhone" else 1) if button else t.choice(
            ["Contact test data","Location test data","Venue test data","Live location test data","Native dice"])
        model=models[index]
        schema = model.model_json_schema()
        names = list(schema["properties"])
        from .config import TelyxError
        from .diagnostic import validation_issues
        def validate(args):
            try:
                model.model_validate(args)
            except ValidationError as exc:
                raise TelyxError("invalid_request", issues=validation_issues(exc, model)) from None
        value = GuidedValues(t, schema).fields(names, set(schema.get("required",[])),
                    initial={"kind":kinds[index]}, title="Optional test data fields", validate=validate)
        value = model.model_validate(value).model_dump(exclude_none=True)
        payload = {"payload":value,**self.op.topic_arguments()}
        if button:
            payload["button"] = {k:button[k] for k in ("message_id","row","column","button_key")}
        t.line("Only the explicitly entered test data will be sent to the active target.", "warning")
        if t.choice(["Send test payload", "Cancel"]) == 0:
            self.op.perform("send_payload", payload)

    def buttons(self, messages):
        t = self.t
        items = [(message, button) for message in messages if not message.get("outgoing")
                 for row in message.get("buttons",[]) for button in row]
        if not items:
            t.line("No observed buttons. Refresh chat history.", "warning")
            t.pause()
            return
        message, button = items[t.choice([f"#{m['message_id']}  {b['text']} [{b.get('kind','callback')}]"
                                          for m,b in items], prompt="Choose observed button")]
        selected = {"message_id":message["message_id"],"row":button["row"],"column":button["column"]}
        context=self.op.topic_arguments()
        kind = button.get("kind")
        if button.get("callback_key") and not button.get("requires_password"):
            self.op.perform("click", {**selected,**context,"callback_key":button["callback_key"]})
        elif kind == "ButtonTypeDefault" and button.get("button_key"):
            self.op.perform("click", {**selected,**context,"button_key":button["button_key"]})
        elif kind in ("ButtonTypeRequestPhone","ButtonTypeRequestGeoLocation") and button.get("button_key"):
            self.payload({**button,**selected})
        else:
            # URL, auth, WebView and other client-only actions are observable,
            # not automatically followed or represented as completed clicks.
            t.show("Observed button - client interaction required", [
                *detail_lines(button),
                "This native button has no supported automatic action in this runtime. Use the appropriate Telegram client."
            ])

    def media_item(self):
        t = self.t
        path = Path(t.ask("Local file path")).expanduser()
        caption = t.ask("Caption (optional)", allow_empty=True, cancel=False)
        value = {"filename":path.name, "artifact":self.op.stage_local_file(path,context=self.op.topic_arguments()), "caption":caption}
        if caption and t.choice(["Plain caption", "Formatted caption"]) == 1:
            value["entities"] = self.entities(caption)
        return value

    def media(self):
        t = self.t
        mode = t.choice(["Photo / video / audio / file", "Album", "Voice note", "Round video note"])
        if mode == 1:
            items = [self.media_item(), self.media_item()]
            while t.choice(["Add file", "Finish album"]) == 0:
                items.append(self.media_item())
            payload = {"files":items}
        else:
            payload = self.media_item()
            if mode in (2,3):
                payload["voice_note" if mode == 2 else "video_note"] = True
        if mode in (0,1):
            payload["force_document"] = t.choice(["Provider media detection", "Send as document"]) == 1
        if t.choice(["Send to selected target", "Reply to message"]) == 1:
            payload["reply_to"] = t.ask("Message ID", lambda v:integer(v,1))
        if t.choice(["Send media", "Cancel"]) == 0:
            self.op.perform("send_album" if mode == 1 else "send_media", {**payload,**self.op.topic_arguments()})

    def filter(self, *, optional=False):
        t = self.t
        labels = ["Exact fields", "Typed predicate", "Advanced match JSON"]
        if optional:
            labels.append("No filter")
        mode = t.choice(labels, prompt="Match observed events")
        if mode == 3:
            return {}
        if mode == 2:
            return {"match":t.ask("Match JSON object",json_object)}
        if mode == 1:
            schema = TypeAdapter(Predicate).json_schema()
            return {"predicate":GuidedValues(t,schema).value(schema,"Predicate")}
        match = {}
        while True:
            key = t.ask("Event field name")
            match[key] = GuidedValues(t).value({},f"Expected {key}")
            if t.choice(["Add another field","Finish match"]) == 1:
                return {"match":match}

    def wait(self):
        after = self.t.ask("Wait after event sequence number", integer)
        match = self.filter()
        duration = self.t.ask("Maximum wait in seconds", seconds)
        self.op.report(self.op.call("wait_event", {**self.op.scope,"after":after,
                                                  **match,"timeout_seconds":duration}))
