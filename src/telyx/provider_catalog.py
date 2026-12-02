# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Discover installed native schema without an arbitrary provider RPC surface."""
from inspect import Parameter, signature, isclass
from telethon import types
from telethon.tl.alltlobjects import LAYER
from telethon.tl.tlobject import TLObject


CATEGORIES = {
    "entities": ("MessageEntity",),
    "buttons": ("InlineButtonType", "ButtonType", "KeyboardButton", "ReplyKeyboard", "ReplyInlineMarkup"),
    "media": ("MessageMedia",),
    "document_attributes": ("DocumentAttribute",),
}


def constructors(category, namespace=types):
    prefixes = CATEGORIES[category]
    for name in sorted(dir(namespace)):
        if not name.startswith(prefixes):
            continue
        cls = getattr(namespace, name)
        if not isclass(cls) or not issubclass(cls, TLObject):
            continue
        try:
            fields = signature(cls).parameters
        except (ValueError, TypeError):
            continue
        yield name, cls, fields


def span_entity_kinds(namespace=types):
    """Pure spans need no new converter when Telegram adds a compatible type."""
    family = namespace.MessageEntityBold.SUBCLASS_OF_ID
    return tuple(name for name, cls, fields in constructors("entities", namespace)
                 if cls.SUBCLASS_OF_ID == family and set(fields) == {"offset", "length"}
                 and name != "MessageEntityUnknown")


def native_type_catalog(category, *, typed_entities=()):
    entries = []
    span_kinds = set(span_entity_kinds()) if category == "entities" else set()
    for name, cls, fields in constructors(category):
        actions = []
        if category == "entities":
            actions = ["observe_span"]
            if name in typed_entities or name in span_kinds:
                actions.append("explicit_formatting")
        elif category == "buttons":
            actions = ["observe_kind"]
            if name == "InlineButtonTypeCallback":
                actions.append("click_callback")
            elif name == "ButtonTypeDefault":
                actions.append("reply_keyboard_text")
            elif name == "ButtonTypeRequestPhone":
                actions.append("send_explicit_contact")
            elif name == "ButtonTypeRequestGeoLocation":
                actions.append("send_explicit_location")
        elif category == "media":
            actions = ["observe_kind"]
            if name in ("MessageMediaDocument", "MessageMediaPhoto"):
                actions.append("download")
        else:
            actions = ["observe_schema"]
        entries.append({
            "kind": name, "constructor_id": cls.CONSTRUCTOR_ID,
            "fields": [{"name": field, "required": parameter.default is Parameter.empty}
                       for field, parameter in fields.items()],
            "local_actions": actions,
        })
    return {"basis": "installed_telethon_schema_not_provider_verification",
            "tl_layer": LAYER, "category": category, "types": entries}
