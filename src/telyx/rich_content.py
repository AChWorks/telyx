# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Typed Bot API RichText, separate from ordinary UTF-16 message entities."""
from typing import Annotated, Literal
from typing_extensions import TypeAliasType
from pydantic import Field, model_validator, model_serializer
from .config import StrictModel


class RichStyle(StrictModel):
    type: Literal["bold","italic","underline","strikethrough","spoiler",
                  "subscript","superscript","marked","code"]
    text: "RichText"


class RichDateTime(StrictModel):
    type: Literal["date_time"]
    text: "RichText"
    unix_time: int
    date_time_format: str


class RichEmoji(StrictModel):
    type: Literal["custom_emoji"]
    custom_emoji_id: str = Field(min_length=1)
    alternative_text: str


class RichExpression(StrictModel):
    type: Literal["mathematical_expression"]
    expression: str


class RichAnchor(StrictModel):
    type: Literal["anchor"]
    name: str


class RichLinkedText(StrictModel):
    type: Literal["url","email_address","phone_number","bank_card_number",
                  "ton_address","mention","hashtag","cashtag","bot_command",
                  "anchor_link","reference","reference_link"]
    text: "RichText"
    url: str | None = None
    email_address: str | None = None
    phone_number: str | None = None
    bank_card_number: str | None = None
    address: str | None = None
    username: str | None = None
    hashtag: str | None = None
    cashtag: str | None = None
    bot_command: str | None = None
    anchor_name: str | None = None
    name: str | None = None
    reference_name: str | None = None

    @model_validator(mode="after")
    def matching_value(self):
        key={"ton_address":"address","mention":"username","anchor_link":"anchor_name",
             "reference":"name","reference_link":"reference_name"}.get(self.type,self.type)
        if {k for k in type(self).model_fields if k not in ("type","text") and
                getattr(self,k) is not None}!={key}:
            raise ValueError("provide the value corresponding to the selected rich text type")
        return self


class RichMentionUser(StrictModel):
    id: int = Field(gt=0)
    is_bot: bool
    first_name: str
    last_name: str | None = None
    username: str | None = None
    language_code: str | None = None


class RichMention(StrictModel):
    type: Literal["text_mention"]
    text: "RichText"
    user: RichMentionUser


class RichWebApp(StrictModel):
    url: str


class RichLoginURL(StrictModel):
    url: str
    forward_text: str | None = None
    request_write_access: bool | None = None


class RichSwitchChat(StrictModel):
    query: str | None = None
    allow_user_chats: bool | None = None
    allow_bot_chats: bool | None = None
    allow_group_chats: bool | None = None
    allow_channel_chats: bool | None = None


class RichCopyText(StrictModel):
    text: str = Field(min_length=1,max_length=256)


class RichDisabled(StrictModel):
    pass


class RichActionButton(StrictModel):
    text: "RichText"
    style: Literal["danger","success","primary","link"] | None = None
    url: str | None = None
    callback_data: str | None = None
    web_app: RichWebApp | None = None
    login_url: RichLoginURL | None = None
    switch_inline_query: str | None = None
    switch_inline_query_current_chat: str | None = None
    switch_inline_query_chosen_chat: RichSwitchChat | None = None
    copy_text: RichCopyText | None = None
    disabled: RichDisabled | None = None

    @model_serializer(mode="wrap")
    def previous_shape(self,handler):
        result=handler(self)
        for key in ("web_app","login_url","switch_inline_query","switch_inline_query_current_chat",
                    "switch_inline_query_chosen_chat","copy_text","disabled"):
            if result.get(key) is None:
                result.pop(key,None)
        return result

    @model_validator(mode="after")
    def action(self):
        if sum(getattr(self,k) is not None for k in type(self).model_fields
               if k not in ("text","style"))!=1:
            raise ValueError("select exactly one native rich button action")
        if self.callback_data is not None and not 1<=len(self.callback_data.encode("utf-8"))<=64:
            raise ValueError("native callback data must be 1-64 UTF-8 bytes")
        def allowed(text):
            if isinstance(text,str):
                return True
            if isinstance(text,list):
                return all(allowed(x) for x in text)
            if isinstance(text,RichDateTime):
                return allowed(text.text)
            return isinstance(text,RichEmoji)
        if not allowed(self.text):
            raise ValueError("native rich buttons accept plain text, custom emoji and date-time")
        return self


class RichInlineButton(StrictModel):
    type: Literal["button"]
    button: RichActionButton


RichText = TypeAliasType("RichText", str | list["RichText"] | Annotated[
    RichStyle | RichDateTime | RichEmoji | RichExpression | RichAnchor |
    RichLinkedText | RichMention | RichInlineButton, Field(discriminator="type")])
for _model in (RichStyle,RichDateTime,RichLinkedText,RichMention,RichActionButton,RichInlineButton):
    _model.model_rebuild()


class RichBlockCaption(StrictModel):
    text: RichText
    credit: RichText | None = None
