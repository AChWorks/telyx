# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Explicitly supplied native test payloads, never device/contact extraction."""
from typing import Annotated, Literal
from pydantic import Field
from telethon import types, utils

from .config import StrictModel, TelyxError
from .values import digest


class ContactPayload(StrictModel):
    kind: Literal["contact"]
    phone_number: str = Field(min_length=1)
    first_name: str = Field(min_length=1)
    last_name: str = ""
    vcard: str = ""


class LocationPayload(StrictModel):
    kind: Literal["location"]
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    accuracy_radius: int | None = Field(default=None, ge=0)


NativePayload = Annotated[ContactPayload | LocationPayload, Field(discriminator="kind")]


class PayloadButton(StrictModel):
    message_id: int = Field(gt=0)
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    button_key: str = Field(min_length=1)


def native_media(payload):
    if isinstance(payload, ContactPayload):
        return types.InputMediaContact(phone_number=payload.phone_number,
            first_name=payload.first_name, last_name=payload.last_name, vcard=payload.vcard)
    return types.InputMediaGeoPoint(geo_point=types.InputGeoPoint(
        lat=payload.latitude, long=payload.longitude, accuracy_radius=payload.accuracy_radius))


def comparable_contact(number, first, last, vcard):
    # Use the native library's phone normalization where it applies.
    # Do not guess phone-number validity or require a real contact.
    return {"kind":"contact", "phone_number":utils.parse_phone(number) or number,
            "first_name":first, "last_name":last, "vcard":vcard}


def comparable_payload(payload):
    if isinstance(payload, ContactPayload):
        return comparable_contact(payload.phone_number, payload.first_name,
                                  payload.last_name, payload.vcard)
    return {"kind":"location", "latitude":float(payload.latitude),
            "longitude":float(payload.longitude), "accuracy_radius":payload.accuracy_radius}


def observed_payload(media):
    if isinstance(media, types.MessageMediaContact):
        return comparable_contact(media.phone_number, media.first_name, media.last_name, media.vcard)
    if isinstance(media, types.MessageMediaGeo) and isinstance(media.geo, types.GeoPoint):
        return {"kind":"location", "latitude":float(media.geo.lat), "longitude":float(media.geo.long),
                "accuracy_radius":media.geo.accuracy_radius}
    return None


def payload_metadata(media):
    data = observed_payload(media)
    if data is None:
        return None
    # Evidence can be compared without repeating raw phone, vCard or
    # precise coordinates in persistent event/operation records.
    return {"kind":data["kind"], "fields_sha256":digest(data)}


def verify_payload(media, payload):
    observed = observed_payload(media)
    expected = comparable_payload(payload)
    if observed is None or observed["kind"] != expected["kind"]:
        raise TelyxError("unconfirmed_native_payload")
    if expected["kind"] == "location" and expected["accuracy_radius"] is None:
        # Omitted accuracy is a provider choice, not an exact requested field.
        expected["accuracy_radius"] = observed["accuracy_radius"]
    if observed != expected:
        if expected["kind"] != "location":
            raise TelyxError("unconfirmed_native_payload")
        # A scoped native message acknowledgement proves the location send,
        # but Telegram may return different coordinates. Do not invent a
        # tolerance, assert exact equality or classify the delivery as lost.
        return {"payload_verified": False,
                "payload_verification": "provider_fields_differ",
                "differing_fields": sorted(key for key in expected if expected[key] != observed[key])}
    return {"payload_verified": True}
