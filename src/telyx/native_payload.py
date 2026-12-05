# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Explicit native payloads and privacy-safe, provider-neutral evidence."""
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


class Coordinates(StrictModel):
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    accuracy_radius: int | None = Field(default=None, ge=0)


class LocationPayload(Coordinates):
    kind: Literal["location"]


class VenuePayload(Coordinates):
    kind: Literal["venue"]
    title: str = Field(min_length=1)
    address: str = Field(min_length=1)
    provider: str = ""
    venue_id: str = ""
    venue_type: str = ""


class LiveLocationFields(Coordinates):
    period: int | None = Field(default=None,gt=0)
    heading: int | None = Field(default=None,ge=1,le=360)
    proximity_radius: int | None = Field(default=None,ge=0,le=100000)


class LiveLocationPayload(LiveLocationFields):
    kind: Literal["live_location"]
    period: int = Field(gt=0)


class DicePayload(StrictModel):
    kind: Literal["dice"]
    emoji: str = Field(min_length=1)


NativePayload = Annotated[ContactPayload | LocationPayload | VenuePayload |
    LiveLocationPayload | DicePayload, Field(discriminator="kind")]
InlinePayload = Annotated[ContactPayload | LocationPayload | VenuePayload |
    LiveLocationPayload, Field(discriminator="kind")]


class PayloadButton(StrictModel):
    message_id: int = Field(gt=0)
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    button_key: str = Field(min_length=1)


def input_geo(payload):
    return types.InputGeoPoint(lat=payload.latitude,long=payload.longitude,
                               accuracy_radius=payload.accuracy_radius)


def native_live_media(fields):
    return types.InputMediaGeoLive(input_geo(fields),period=fields.period,
        heading=fields.heading,proximity_notification_radius=fields.proximity_radius)


def native_media(payload):
    if isinstance(payload,ContactPayload):
        return types.InputMediaContact(phone_number=payload.phone_number,
            first_name=payload.first_name,last_name=payload.last_name,vcard=payload.vcard)
    if isinstance(payload,VenuePayload):
        return types.InputMediaVenue(input_geo(payload),payload.title,payload.address,
            payload.provider,payload.venue_id,payload.venue_type)
    if isinstance(payload,LiveLocationPayload):
        return native_live_media(payload)
    if isinstance(payload,DicePayload):
        return types.InputMediaDice(payload.emoji)
    return types.InputMediaGeoPoint(geo_point=input_geo(payload))


def comparable_contact(number,first,last,vcard):
    return {"kind":"contact","phone_number":utils.parse_phone(number) or number,
            "first_name":first,"last_name":last,"vcard":vcard}


def comparable_payload(payload):
    if isinstance(payload,ContactPayload):
        return comparable_contact(payload.phone_number,payload.first_name,
                                  payload.last_name,payload.vcard)
    result=payload.model_dump()
    return result


def geo_fields(geo):
    return {"latitude":float(geo.lat),"longitude":float(geo.long),
            "accuracy_radius":geo.accuracy_radius}


def observed_payload(media):
    if isinstance(media,types.MessageMediaContact):
        return comparable_contact(media.phone_number,media.first_name,media.last_name,media.vcard)
    if isinstance(media,types.MessageMediaDice):
        return {"kind":"dice","emoji":media.emoticon,"value":media.value}
    if not isinstance(media,(types.MessageMediaGeo,types.MessageMediaVenue,types.MessageMediaGeoLive)) or not isinstance(media.geo,types.GeoPoint):
        return None
    result={"kind":"location",**geo_fields(media.geo)}
    if isinstance(media,types.MessageMediaVenue):
        result.update(kind="venue",title=media.title,address=media.address,provider=media.provider,
                      venue_id=media.venue_id,venue_type=media.venue_type)
    elif isinstance(media,types.MessageMediaGeoLive):
        result.update(kind="live_location",period=media.period,heading=media.heading,
                      proximity_radius=media.proximity_notification_radius)
    return result


def evidence(data):
    if data is None:
        return None
    row={"kind":data["kind"],"fields_sha256":digest(data)}
    if data["kind"]=="dice":
        row.update(emoji=data["emoji"],value=data["value"])
    if data["kind"]=="live_location":
        row["period"]=data["period"]
    return row


def payload_metadata(media):
    return evidence(observed_payload(media))


def compare_payload(actual,expected):
    if actual is None or actual["kind"]!=expected["kind"]:
        raise TelyxError("unconfirmed_native_payload")
    expected=dict(expected)
    if expected["kind"]=="dice":
        if type(actual.get("value")) is not int or actual["value"]<=0 or actual["emoji"]!=expected["emoji"]:
            raise TelyxError("unconfirmed_native_payload")
        return {"payload_verified":True,"native_random_value":actual["value"]}
    for key in ("accuracy_radius","heading","proximity_radius","period"):
        if key in expected and expected[key] is None:
            expected[key]=actual.get(key)
    if actual==expected:
        return {"payload_verified":True}
    if expected["kind"]=="contact":
        raise TelyxError("unconfirmed_native_payload")
    # Telegram may quantize coordinates or normalize venue/location metadata.
    # Return acknowledged delivery, but never certify unequal requested fields.
    return {"payload_verified":False,"payload_verification":"provider_fields_differ",
            "differing_fields":sorted(k for k in expected if expected[k]!=actual.get(k))}


def verify_payload(media,payload):
    return compare_payload(observed_payload(media),comparable_payload(payload))


def bot_live_fields(fields):
    result={"latitude":fields.latitude,"longitude":fields.longitude}
    for key,native in (("accuracy_radius","horizontal_accuracy"),("period","live_period"),
                       ("heading","heading"),("proximity_radius","proximity_alert_radius")):
        if getattr(fields,key,None) is not None:
            result[native]=getattr(fields,key)
    return result


def bot_payload_arguments(payload):
    if isinstance(payload,ContactPayload):
        return "sendContact",payload.model_dump(exclude={"kind"})
    if isinstance(payload,DicePayload):
        return "sendDice",{"emoji":payload.emoji}
    if isinstance(payload,VenuePayload):
        result={"latitude":payload.latitude,"longitude":payload.longitude,
                "title":payload.title,"address":payload.address}
        if payload.provider in ("foursquare","gplaces"):
            prefix="foursquare" if payload.provider=="foursquare" else "google_place"
            for key,suffix in (("venue_id","id"),("venue_type","type")):
                if getattr(payload,key):
                    result[prefix+"_"+suffix]=getattr(payload,key)
        elif payload.provider or payload.venue_id or payload.venue_type:
            raise TelyxError("bot_api_venue_provider_unrepresentable",effect_dispatched=False)
        if payload.accuracy_radius is not None:
            raise TelyxError("bot_api_venue_accuracy_unrepresentable",effect_dispatched=False)
        return "sendVenue",result
    return "sendLocation",bot_live_fields(payload)


def bot_observed_payload(message):
    for kind in ("contact","dice","venue","location"):
        native=message.get(kind)
        if not isinstance(native,dict):
            continue
        if kind=="contact":
            if not all(isinstance(native.get(k),str) for k in ("phone_number","first_name")):
                raise TelyxError("bot_actor_payload_unconfirmed")
            return comparable_contact(native["phone_number"],native["first_name"],
                native.get("last_name",""),native.get("vcard",""))
        if kind=="dice":
            if not isinstance(native.get("emoji"),str) or type(native.get("value")) is not int:
                raise TelyxError("bot_actor_payload_unconfirmed")
            return {"kind":"dice","emoji":native["emoji"],"value":native["value"]}
        geo=native.get("location") if kind=="venue" else native
        if not isinstance(geo,dict) or any(type(geo.get(k)) not in (int,float) for k in ("latitude","longitude")):
            raise TelyxError("bot_actor_payload_unconfirmed")
        row={"kind":"location","latitude":float(geo["latitude"]),"longitude":float(geo["longitude"]),
             "accuracy_radius":geo.get("horizontal_accuracy")}
        if kind=="venue":
            if not all(isinstance(native.get(k),str) for k in ("title","address")):
                raise TelyxError("bot_actor_payload_unconfirmed")
            provider=("foursquare" if native.get("foursquare_id") or native.get("foursquare_type")
                      else "gplaces" if native.get("google_place_id") or native.get("google_place_type") else "")
            prefix="foursquare" if provider=="foursquare" else "google_place"
            row.update(kind="venue",title=native["title"],address=native["address"],provider=provider,
                       venue_id=native.get(prefix+"_id",""),venue_type=native.get(prefix+"_type",""))
        elif geo.get("live_period") is not None:
            row.update(kind="live_location",period=geo["live_period"],heading=geo.get("heading"),
                       proximity_radius=geo.get("proximity_alert_radius"))
        return row
    return None
