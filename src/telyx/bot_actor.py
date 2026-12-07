# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Explicit Bot API actor operations, never a user-session impersonation."""
import asyncio
import time
from datetime import datetime
from contextlib import nullcontext, AsyncExitStack

from .bot_api import redact_json
from .config import TelyxError
from .message_content import redact_projected_links,observed_fields
from .store import digest, encode, now
from .models import Scope, Events
from .native_bot_content import ContentFiles
from .native_bot_membership import MEMBERSHIP_MUTATIONS,execute_membership
from .native_payload import (comparable_contact,comparable_payload,bot_payload_arguments,bot_observed_payload,
                             evidence as payload_evidence,compare_payload,bot_live_fields)

ACK_SUBMISSION_STAGE = "bot_actor_queue_ack_intent"
COMMERCE_MUTATIONS = frozenset({"bot_actor_stars_invoice_send","bot_actor_pre_checkout_answer","bot_actor_paid_media_send"})
COMMERCE_SUBMISSION_STAGE = "bot_actor_commerce_submission"
# These operations have one native write after scope/identity/content preparation.
INTERACTIVE_MUTATIONS = frozenset({
    "bot_actor_inline_answer", "bot_actor_inline_callback", "bot_actor_guest_answer",
    "bot_actor_inline_edit", "bot_actor_inline_widget_edit",
    "bot_actor_ephemeral_send", "bot_actor_ephemeral_edit", "bot_actor_ephemeral_delete",
    "bot_actor_ephemeral_callback", "bot_actor_rich_send", "bot_actor_rich_edit",
    "bot_actor_draft_send", "bot_actor_widget_send", "bot_actor_shared_widget_send",
    "bot_actor_widget_answer", "bot_actor_widget_edit", "bot_actor_shared_widget_edit",
    "bot_actor_topic_create", "bot_actor_topic_edit", "bot_actor_topic_action",
    "bot_actor_live_photo_send", "bot_actor_live_photo_edit",
})
INTERACTIVE_SUBMISSION_STAGE = "bot_actor_interactive_submission"


ENTITIES = {
    "MessageEntityMention":"mention", "MessageEntityHashtag":"hashtag",
    "MessageEntityCashtag":"cashtag", "MessageEntityBotCommand":"bot_command",
    "MessageEntityUrl":"url", "MessageEntityEmail":"email", "MessageEntityPhone":"phone_number",
    "MessageEntityBold":"bold", "MessageEntityItalic":"italic", "MessageEntityUnderline":"underline",
    "MessageEntityStrike":"strikethrough", "MessageEntitySpoiler":"spoiler",
    "MessageEntityCode":"code", "MessageEntityPre":"pre", "MessageEntityTextUrl":"text_link",
    "MessageEntityCustomEmoji":"custom_emoji", "MessageEntityBlockquote":"blockquote",
}
MESSAGE_UPDATES = frozenset({"message","edited_message","channel_post","edited_channel_post",
                             "business_message","edited_business_message","guest_message"})


def require_id(value,kind="bot_actor_identity_unconfirmed",*,positive=True):
    if type(value) is not int or (value<=0 if positive else value==0):
        raise TelyxError(kind)
    return value


def user_id(value):
    if not isinstance(value,dict):
        raise TelyxError("bot_actor_user_unconfirmed")
    return require_id(value.get("id"),"bot_actor_user_unconfirmed")


def chat_projection(value,expected=None):
    if not isinstance(value,dict):
        raise TelyxError("bot_actor_chat_unconfirmed")
    mid=require_id(value.get("id"),"bot_actor_chat_unconfirmed",positive=False)
    if expected is not None and mid!=expected:
        raise TelyxError("bot_actor_chat_mismatch")
    if not isinstance(value.get("type"),str):
        raise TelyxError("bot_actor_chat_unconfirmed")
    result={"chat_id":mid,"chat_type":value["type"]}
    for key in ("title","username","first_name","last_name","is_forum","is_direct_messages"):
        if key in value:
            result["chat_"+key]=value[key]
    return result


def business_projection(value,expected):
    if (not isinstance(expected,str) or not expected or not isinstance(value,dict)
            or value.get("id")!=expected or type(value.get("is_enabled")) is not bool):
        raise TelyxError("bot_actor_business_identity_unconfirmed")
    owner=user_id(value.get("user"))
    chat=require_id(value.get("user_chat_id"),"bot_actor_business_identity_unconfirmed")
    rights=value.get("rights") or {}
    if not isinstance(rights,dict) or any(type(v) is not bool for v in rights.values()):
        raise TelyxError("bot_actor_business_rights_unconfirmed")
    return {"business_connection_id":expected,"owner_id":owner,"user_chat_id":chat,
            "is_enabled":value["is_enabled"],"rights":rights}


def text_entities(entities):
    if entities is None:
        return None
    result=[]
    for entity in entities:
        native=ENTITIES.get(entity.kind)
        if native is None:
            raise TelyxError("bot_api_entity_unavailable",entity_kind=entity.kind)
        row={"type":native,"offset":entity.offset,"length":entity.length}
        if entity.kind=="MessageEntityPre":
            if entity.language:
                row["language"]=entity.language
        elif entity.kind=="MessageEntityTextUrl":
            row["url"]=entity.url
        elif entity.kind=="MessageEntityCustomEmoji":
            row["custom_emoji_id"]=str(entity.document_id)
        elif entity.kind=="MessageEntityBlockquote" and entity.collapsed:
            row["type"]="expandable_blockquote"
        result.append(row)
    return result


def markup(req):
    reply=getattr(req,"reply_markup",None)
    if reply is not None:
        value=reply.model_dump(exclude_none=True,exclude={"kind"})
        if reply.kind=="remove":
            value["remove_keyboard"]=True
        elif reply.kind=="force_reply":
            value["force_reply"]=True
        return value
    keyboard=getattr(req,"inline_keyboard",None)
    if keyboard is None:
        return None
    result={"inline_keyboard":[[button.model_dump(exclude_none=True) for button in row] for row in keyboard]}
    force=getattr(req,"inline_force_reply",None)
    if force is not None:
        result["force_reply"]=force
    return result


def inline_button_projection(button):
    # Keep supported native actions, not arbitrary new provider payloads.
    fields=("text","callback_data","url","style","icon_custom_emoji_id",
            "switch_inline_query","switch_inline_query_current_chat")
    result={k:button[k] for k in fields if isinstance(button.get(k),str)}
    for name,keys in (("web_app",("url",)),("copy_text",("text",)),
                      ("switch_inline_query_chosen_chat",("query","allow_user_chats","allow_bot_chats",
                         "allow_group_chats","allow_channel_chats")),("disabled",())):
        value=button.get(name)
        if isinstance(value,dict):
            result[name]={k:value[k] for k in keys if type(value.get(k)) in (str,bool)}
    unknown=set(button)-set(result)
    if unknown:
        result["unprojected_fields"]=sorted(unknown)
    return result


def normalized_inline_keyboard(rows):
    # Telegram can omit default false/empty optional chosen-chat values.
    # Preserve exact explicit nondefault actions, icons, styles and text.
    normalized=[]
    for row in rows:
        line=[]
        for item in row:
            button=dict(item)
            selector=button.get("switch_inline_query_chosen_chat")
            if isinstance(selector,dict):
                button["switch_inline_query_chosen_chat"]={k:v for k,v in selector.items()
                    if v is not False and not (k=="query" and v=="")}
            line.append(button)
        normalized.append(line)
    return normalized


def inline_result(item):
    kind=getattr(item,"kind","article")
    row={"id":item.id}
    keyboard=markup(item)
    if keyboard is not None:
        row["reply_markup"]=keyboard
    if kind in ("article","rich_article"):
        row.update(type="article",title=item.title)
        if item.description is not None:
            row["description"]=item.description
        if kind=="rich_article":
            row["input_message_content"]={"rich_message":ContentFiles(uploads=False,urls=False).rich(item.rich_message)}
        else:
            content={"message_text":item.text}
            if item.entities is not None:
                content["entities"]=text_entities(item.entities)
            if getattr(item,"link_preview_options",None) is not None:
                content["link_preview_options"]=item.link_preview_options.model_dump(exclude_none=True)
            row["input_message_content"]=content
    elif kind in ("widget_article","shared_widget_article"):
        row.update(type="article",title=item.title)
        if item.description is not None:
            row["description"]=item.description
        names=("html","width","height","public_data","chat_data","caption","show_caption_above_media",
               "allow_queries","is_shared") if kind=="widget_article" else (
                   "widget_id","chat_data","caption","show_caption_above_media")
        content={k:getattr(item,k) for k in names if getattr(item,k) is not None}
        if item.entities is not None:
            content["caption_entities"]=text_entities(item.entities)
        row["input_message_content"]=content
    elif kind=="payload":
        native,payload=bot_payload_arguments(item.payload)
        row.update(type={"sendContact":"contact","sendLocation":"location","sendVenue":"venue"}[native],**payload)
        if native=="sendLocation":
            row["title"]=item.title
    elif kind=="cached":
        row.update(type=item.media_kind)
        row[("mpeg4" if item.media_kind=="mpeg4_gif" else item.media_kind)+"_file_id"]=item.file_id
        for key in ("title","description","caption"):
            if getattr(item,key) is not None:
                row[key]=getattr(item,key)
        if item.entities is not None:
            row["caption_entities"]=text_entities(item.entities)
    else:
        raise TelyxError("bot_actor_inline_result_unavailable")
    return row


def message_projection(value):
    if not isinstance(value,dict):
        raise TelyxError("bot_actor_message_unconfirmed")
    mid=value.get("message_id")
    if type(mid) is not int or mid<0:
        raise TelyxError("bot_actor_message_unconfirmed")
    row={"message_id":mid,**chat_projection(value.get("chat"))}
    if mid==0 or "ephemeral_message_id" in value:
        row["ordinary_message_available"]=False
    if "ephemeral_message_id" in value:
        eid=value["ephemeral_message_id"]
        if type(eid) is not int:
            raise TelyxError("bot_actor_ephemeral_identity_unconfirmed")
        row["ephemeral_message_id"]=eid
        row["receiver_user_id"]=user_id(value.get("receiver_user"))
    elif value.get("receiver_user") is not None:
        row["receiver_user_id"]=user_id(value["receiver_user"])
    for key in ("text","caption","date","edit_date","business_connection_id"):
        if key in value:
            row[key]=value[key]
    if value.get("message_thread_id") is not None:
        row["topic_id"]=require_id(value["message_thread_id"])
    if isinstance(value.get("direct_messages_topic"),dict):
        topic=value["direct_messages_topic"]
        row["direct_messages_topic_id"]=require_id(topic.get("topic_id"))
        if topic.get("user") is not None:
            row["thread_peer_id"]=user_id(topic["user"])
    for field,destination in (("from","sender_id"),("sender_business_bot","sender_business_bot_id")):
        if value.get(field) is not None:
            row[destination]=user_id(value[field])
    if isinstance(value.get("from"),dict) and type(value["from"].get("is_bot")) is bool:
        row["sender_is_bot"]=value["from"]["is_bot"]
    if value.get("sender_chat") is not None:
        row["sender_chat_id"]=chat_projection(value["sender_chat"])["chat_id"]
    if value.get("reply_to_message") is not None:
        reply=value["reply_to_message"]
        if not isinstance(reply,dict):
            raise TelyxError("bot_actor_reply_unconfirmed")
        if "ephemeral_message_id" in reply:
            if type(reply["ephemeral_message_id"]) is not int:
                raise TelyxError("bot_actor_reply_unconfirmed")
            row["reply_ephemeral_message_id"]=reply["ephemeral_message_id"]
            if reply.get("receiver_user") is not None:
                row["reply_receiver_user_id"]=user_id(reply["receiver_user"])
        else:
            row["reply_to"]=require_id(reply.get("message_id"))
        if reply.get("chat") is not None:
            row["reply_chat_id"]=chat_projection(reply["chat"])["chat_id"]
    for key in ("entities","caption_entities"):
        if isinstance(value.get(key),list):
            row[key]=[{k:v for k,v in e.items() if k in
                ("type","offset","length","language","url","custom_emoji_id")} for e in value[key] if isinstance(e,dict)]
    if isinstance(value.get("reply_markup"),dict):
        keyboard=value["reply_markup"].get("inline_keyboard")
        if isinstance(keyboard,list):
            row["inline_keyboard"]=[[inline_button_projection(b) for b in buttons if isinstance(b,dict)]
                for buttons in keyboard if isinstance(buttons,list)]
            force=value["reply_markup"].get("force_reply")
            if type(force) is bool:
                row["inline_force_reply"]=force
    row["media_kinds"]=[kind for kind in ("animation","audio","document","photo","sticker","video",
                                           "video_note","voice","contact","location","poll","venue","live_photo","dice","invoice","paid_media")
                        if kind in value]
    native_payload=bot_observed_payload(value)
    if native_payload is not None:
        row["payload"]=payload_evidence(native_payload)
    media={}
    for kind in row["media_kinds"]:
        item=value[kind]
        if isinstance(item,list) and kind=="photo":
            item=item[-1] if item else None
        if isinstance(item,dict) and isinstance(item.get("file_unique_id"),str):
            media[kind]={key:item[key] for key in ("file_unique_id","file_size","file_name","mime_type",
                "width","height","duration") if key in item}
    if media:
        row["media"]=media
    if isinstance(value.get("live_photo"),dict):
        live=value["live_photo"]
        if "live_photo" in media:
            static=live.get("photo",value.get("photo"))
            if isinstance(static,list) and static and isinstance(static[-1],dict):
                item=static[-1]
                if isinstance(item.get("file_unique_id"),str):
                    row["live_photo_static"]={key:item[key] for key in ("file_unique_id","width","height","file_size") if key in item}
    if isinstance(value.get("forward_origin"),dict):
        row["forward_origin"]=origin_projection(value["forward_origin"])
    if isinstance(value.get("poll"),dict):
        row["poll"]=poll_projection(value["poll"])
    if "paid_media" in value:
        from .bot_commerce import paid_media_info
        row["paid_media"]=paid_media_info(value["paid_media"])
        if type(value.get("show_caption_above_media")) is bool:
            row["show_caption_above_media"]=value["show_caption_above_media"]
    if "invoice" in value:
        row["invoice"]={**native_fields(value["invoice"],{"title":str,"description":str,
            "currency":str,"total_amount":int},kind="bot_actor_invoice_unconfirmed"),
            **private_refs(value["invoice"],("start_parameter",))}
    if isinstance(value.get("widget"),dict):
        widget=value["widget"]
        if not isinstance(widget.get("html"),str):
            raise TelyxError("bot_actor_widget_unconfirmed")
        row["widget"]={**native_fields(widget,{"id":str,"width":int,"height":int}),
                       **private_refs(widget,("html","public_data","chat_data"))}
    if isinstance(value.get("rich_message"),dict):
        rich=value["rich_message"]
        blocks=rich.get("blocks")
        if not isinstance(blocks,list) or any(not isinstance(b,dict) or not isinstance(b.get("type"),str) for b in blocks):
            raise TelyxError("bot_actor_rich_content_unconfirmed")
        row["rich_content"]={"block_types":[b["type"] for b in blocks],
                            "blocks_sha256":digest(blocks)}
        if type(rich.get("is_rtl")) is bool:
            row["rich_content"]["is_rtl"]=rich["is_rtl"]
    for key in ("media_group_id","guest_query_id"):
        if isinstance(value.get(key),str):
            row[key]=value[key]
    for field,destination in (("via_bot","via_bot_id"),("guest_bot_caller_user","guest_bot_caller_id")):
        if value.get(field) is not None:
            row[destination]=user_id(value[field])
    if value.get("guest_bot_caller_chat") is not None:
        row["guest_bot_caller_chat_id"]=chat_projection(value["guest_bot_caller_chat"])["chat_id"]
    effect=value.get("effect_id")
    if isinstance(effect,str):
        row["message_effect_id"]=effect
    preview=value.get("link_preview_options")
    if isinstance(preview,dict):
        row["link_preview"]={k:bool(preview.get(k)) for k in ("is_disabled","prefer_large_media",
                            "prefer_small_media","show_above_text")}
        if isinstance(preview.get("url"),str):
            row["link_preview"]["url_sha256"]=digest(preview["url"])
    quote=value.get("quote")
    if isinstance(quote,dict) and isinstance(quote.get("text"),str):
        row["reply_quote"]={"text_sha256":digest(quote["text"])}
        if type(quote.get("position")) is int:
            row["reply_quote"]["position"]=quote["position"]
        row["reply_quote"]["entities_sha256"]=digest(quote.get("entities",[]))
    row.update(native_fields(value,{"is_topic_message":bool,"has_protected_content":bool,
        "is_automatic_forward":bool,"is_from_offline":bool}))
    service=service_metadata(value)
    if service:
        row["service"]=service
    return row


def origin_projection(value):
    kind=value.get("type")
    row={"kind":kind,"date":value.get("date")}
    if kind=="user":
        row["sender_id"]=user_id(value.get("sender_user"))
    elif kind=="hidden_user":
        row["sender_name"]=value.get("sender_user_name")
    elif kind=="chat":
        row["sender_chat_id"]=chat_projection(value.get("sender_chat"))["chat_id"]
    elif kind=="channel":
        row["source_chat_id"]=chat_projection(value.get("chat"))["chat_id"]
        row["source_message_id"]=require_id(value.get("message_id"))
    else:
        row["metadata_only"]=True
    if isinstance(value.get("author_signature"),str):
        row["author_signature"]=value["author_signature"]
    return row


def poll_projection(value):
    if (not isinstance(value,dict) or not isinstance(value.get("id"),str) or not value["id"]
            or not isinstance(value.get("question"),str) or not isinstance(value.get("options"),list)
            or any(type(value.get(key)) is not bool for key in
                ("is_closed","is_anonymous","allows_multiple_answers"))
            or value.get("type") not in ("regular","quiz")):
        raise TelyxError("bot_actor_poll_unconfirmed")
    options=[]
    for option in value["options"]:
        if not isinstance(option,dict) or not isinstance(option.get("text"),str):
            raise TelyxError("bot_actor_poll_unconfirmed")
        entry={"text":option["text"]}
        if type(option.get("voter_count")) is int:
            entry["voter_count"]=option["voter_count"]
        if isinstance(option.get("text_entities"),list):
            entry["text_entities"]=option["text_entities"]
        options.append(entry)
    row={"poll_id":value["id"],"question":value["question"],"options":options,
         "is_closed":value["is_closed"],"is_anonymous":value["is_anonymous"],
         "allows_multiple_answers":value["allows_multiple_answers"],"type":value["type"]}
    for key in ("total_voter_count","correct_option_ids","correct_option_id","open_period",
                "close_date","explanation","explanation_entities","question_entities"):
        if key in value:
            row[key]=value[key]
    return row


def bot_delivery_evidence(req,row):
    evidence={}
    effect=getattr(req,"message_effect_id",None)
    if effect is not None:
        actual=row.get("message_effect_id")
        evidence["message_effect_id"]=("not_observed" if actual is None else
            "matched" if actual==str(effect) else "provider_fields_differ")
    protected=getattr(req,"protect_content",None)
    if protected is not None:
        evidence["protect_content"]="matched" if row.get("has_protected_content",False)==protected else "provider_fields_differ"
    if getattr(req,"silent",None) is not None:
        # Bot API Message does not expose the silent delivery flag.
        evidence["silent"]="not_observed"
    quote=getattr(req,"reply_quote",None)
    if quote is not None:
        expected={"text_sha256":digest(quote.text)}
        if quote.position is not None:
            expected["position"]=quote.position
        if quote.entities is not None:
            expected["entities_sha256"]=digest(text_entities(quote.entities))
        evidence["reply_quote"]=observed_fields(expected,row.get("reply_quote"))
    preview=getattr(req,"link_preview_options",None)
    if preview is not None:
        expected=preview.model_dump(exclude_none=True,exclude={"url"})
        if preview.url is not None:
            expected["url_sha256"]=digest(preview.url)
        evidence["link_preview_options"]=observed_fields(expected,row.get("link_preview"))
    return {"delivery_verification":evidence} if evidence else {}


def verify_route(value,req,bot_id,business):
    row=message_projection(value)
    if row["message_id"]<=0 or "ephemeral_message_id" in row:
        raise TelyxError("bot_actor_message_not_yet_available")
    if row["chat_id"]!=req.chat_id or row.get("business_connection_id")!=getattr(req,"business_connection_id",None):
        raise TelyxError("bot_actor_message_scope_mismatch")
    if getattr(req,"message_id",None) is not None and row["message_id"]!=req.message_id:
        raise TelyxError("bot_actor_message_identity_mismatch")
    if getattr(req,"topic_id",None) is not None and row.get("topic_id")!=req.topic_id:
        raise TelyxError("bot_actor_message_topic_mismatch")
    if getattr(req,"direct_messages_topic_id",None) is not None and (
            row.get("direct_messages_topic_id")!=req.direct_messages_topic_id):
        raise TelyxError("bot_actor_direct_topic_mismatch")
    if getattr(req,"reply_to",None) is not None and (
            row.get("reply_to")!=req.reply_to or row.get("reply_chat_id")!=req.chat_id):
        raise TelyxError("bot_actor_reply_unconfirmed")
    if business is not None:
        if row.get("sender_business_bot_id") not in (None,bot_id):
            raise TelyxError("bot_actor_message_sender_mismatch")
        # An edit can target a message originally sent by the Business user.
        if getattr(req,"message_id",None) is None and row.get("sender_business_bot_id")!=bot_id:
            raise TelyxError("bot_actor_business_sender_unconfirmed")
    elif row["chat_type"]!="channel" and "sender_chat_id" not in row and row.get("sender_id")!=bot_id:
        raise TelyxError("bot_actor_message_sender_mismatch")
    row.update(bot_delivery_evidence(req,row))
    return row


def verify_format(row,expected_entities,expected_markup,*,field="entities"):
    if expected_entities is not None:
        actual=list(row.get(field,[]))
        for item in expected_entities:
            if item not in actual:
                raise TelyxError("bot_actor_entities_unconfirmed")
            actual.remove(item)
        manual=set(ENTITIES.values())-{"mention","hashtag","cashtag","bot_command","url","email","phone_number"}
        if any(item.get("type") in manual|{"expandable_blockquote","text_mention"} for item in actual):
            raise TelyxError("bot_actor_entities_unconfirmed")
    if expected_markup is not None:
        if normalized_inline_keyboard(row.get("inline_keyboard",[]))!=normalized_inline_keyboard(expected_markup["inline_keyboard"]):
            raise TelyxError("bot_actor_keyboard_unconfirmed")
        if "force_reply" in expected_markup and row.get("inline_force_reply",False)!=expected_markup["force_reply"]:
            raise TelyxError("bot_actor_force_reply_unconfirmed")
    return row


def verify_media(row,media,kind,entities,keyboard=None):
    if kind not in row["media_kinds"] or kind not in row.get("media",{}):
        raise TelyxError("bot_actor_media_unconfirmed")
    if row.get("caption","")!=media.caption:
        raise TelyxError("bot_actor_caption_unconfirmed")
    verify_format(row,entities,keyboard,field="caption_entities")
    return {**row,"source":media.content_ref.model_dump(),"delivery_bytes_verified":False}


def input_media(media,kind,field,entities):
    item={"type":kind,"media":"attach://"+field,"caption":media.caption}
    if entities is not None:
        item["caption_entities"]=entities
    return item


def verify_message(value,req,bot_id,business,expected_entities,expected_markup):
    row=verify_route(value,req,bot_id,business)
    if row.get("text")!=req.text:
        raise TelyxError("bot_actor_message_text_unconfirmed")
    return verify_format(row,expected_entities,expected_markup)


def verify_payload(value,req,bot_id,business,keyboard):
    row=verify_route(value,req,bot_id,business)
    actual=bot_observed_payload(value)
    row.update(compare_payload(actual,comparable_payload(req.payload)))
    row["payload"]=payload_evidence(actual)
    return verify_format(row,None,keyboard)


def access_projection(value):
    if not isinstance(value,dict) or type(value.get("is_access_restricted")) is not bool:
        raise TelyxError("managed_bot_access_unconfirmed")
    users=value.get("added_users",[])
    if not isinstance(users,list):
        raise TelyxError("managed_bot_access_unconfirmed")
    ids=[user_id(user) for user in users]
    if len(ids)!=len(set(ids)) or (ids and not value["is_access_restricted"]):
        raise TelyxError("managed_bot_access_unconfirmed")
    return {"is_access_restricted":value["is_access_restricted"],"added_user_ids":sorted(ids)}


def native_fields(value, fields, *, kind="bot_actor_update_unconfirmed"):
    if not isinstance(value,dict):
        raise TelyxError(kind)
    result={}
    for key,typ in fields.items():
        if key in value:
            if type(value[key]) is not typ:
                raise TelyxError(kind,field=key)
            result[key]=value[key]
    return result


def private_refs(value,fields):
    # Native opaque payloads may contain credentials or private checkout,
    # contact, widget or invitation data. Keep exact correlation, not raw data.
    if not isinstance(value,dict):
        raise TelyxError("bot_actor_update_unconfirmed")
    return {key+"_sha256":digest(value[key]) for key in fields if key in value}


def member_state(value):
    if not isinstance(value,dict) or not isinstance(value.get("status"),str):
        raise TelyxError("bot_actor_member_unconfirmed")
    return {"user_id":user_id(value.get("user")),"status":value["status"],
            "rights":{k:v for k,v in value.items() if type(v) is bool},
            **native_fields(value,{"until_date":int,"custom_title":str,"tag":str})}


def invite_metadata(value):
    result=native_fields(value,{"name":str,"creates_join_request":bool,"is_primary":bool,
        "is_revoked":bool,"expire_date":int,"member_limit":int,"pending_join_request_count":int,
        "subscription_period":int,"subscription_price":int})
    if "creator" in value:
        result["creator_id"]=user_id(value["creator"])
    result.update(private_refs(value,("invite_link",)))
    return result


def reaction_choice(value):
    result=native_fields(value,{"type":str,"emoji":str,"custom_emoji_id":str})
    if "type" not in result:
        raise TelyxError("bot_actor_reaction_unconfirmed")
    if result["type"] not in ("emoji","custom_emoji","paid"):
        result["metadata_only"]=True
    return result


def reaction_list(values):
    if not isinstance(values,list):
        raise TelyxError("bot_actor_reaction_unconfirmed")
    return [reaction_choice(item) for item in values]


def boost_source(value):
    row=native_fields(value,{"source":str,"giveaway_message_id":int,"prize_star_count":int,"is_unclaimed":bool})
    if "user" in value:
        row["user_id"]=user_id(value["user"])
    return row


def payment_metadata(value):
    return {**native_fields(value,{"currency":str,"total_amount":int,"subscription_expiration_date":int,
        "is_recurring":bool,"is_first_recurring":bool}),**private_refs(value,
        ("invoice_payload","telegram_payment_charge_id","provider_payment_charge_id","shipping_option_id","order_info"))}


def service_metadata(value):
    # Explicit native service families, not a recursive raw-object dump.
    rows={}
    for key in ("new_chat_members","left_chat_member","managed_bot_created","users_shared","chat_shared",
                "web_app_data","successful_payment","refunded_payment","message_auto_delete_timer_changed",
                "write_access_allowed","forum_topic_created","forum_topic_edited","forum_topic_closed",
                "forum_topic_reopened","general_forum_topic_hidden","general_forum_topic_unhidden",
                "chat_owner_left","chat_owner_changed"):
        if key not in value:
            continue
        item=value[key]
        if key!="new_chat_members" and not isinstance(item,dict):
            raise TelyxError("bot_actor_service_unconfirmed")
        if key=="new_chat_members":
            if not isinstance(item,list):
                raise TelyxError("bot_actor_service_unconfirmed")
            row={"user_ids":[user_id(user) for user in item]}
        elif key=="left_chat_member":
            row={"user_id":user_id(item)}
        elif key=="managed_bot_created":
            row={"bot_id":user_id(item.get("bot"))}
        elif key=="users_shared":
            if not isinstance(item,dict) or not isinstance(item.get("users"),list):
                raise TelyxError("bot_actor_service_unconfirmed")
            row={**native_fields(item,{"request_id":int}),"user_ids":[require_id(u.get("user_id") if isinstance(u,dict) else None) for u in item["users"]]}
        elif key=="chat_shared":
            row={**native_fields(item,{"request_id":int}),"chat_id":require_id(item.get("chat_id"),positive=False)}
        elif key=="web_app_data":
            row={**native_fields(item,{"button_text":str}),**private_refs(item,("data",))}
        elif key in ("successful_payment","refunded_payment"):
            row=payment_metadata(item)
        elif key=="message_auto_delete_timer_changed":
            row=native_fields(item,{"message_auto_delete_time":int})
        elif key=="write_access_allowed":
            row=native_fields(item,{"from_request":bool,"from_attachment_menu":bool,"web_app_name":str})
        elif key in ("chat_owner_left","chat_owner_changed"):
            row={"user_id":user_id(item["new_owner"])} if item.get("new_owner") is not None else {}
        else:
            row=native_fields(item,{"name":str,"icon_color":int,"icon_custom_emoji_id":str,"is_name_implicit":bool})
        rows[key]=row
    return rows


def related_message_peers(message):
    peers={message[key] for key in ("chat_id","sender_id","sender_chat_id","sender_business_bot_id",
        "reply_chat_id","thread_peer_id","via_bot_id","guest_bot_caller_id","guest_bot_caller_chat_id",
        "receiver_user_id","reply_receiver_user_id")
        if type(message.get(key)) is int}
    origin=message.get("forward_origin",{})
    peers.update(origin[key] for key in ("sender_id","sender_chat_id","source_chat_id") if type(origin.get(key)) is int)
    for row in message.get("service",{}).values():
        peers.update(row[k] for k in ("user_id","bot_id","chat_id") if type(row.get(k)) is int)
        peers.update(row.get("user_ids",[]))
    return peers


def update_related_peers(row):
    # Also reconstruct related identities from historical projections where
    # a newer field-aware check can identify them without raw payload access.
    related=set(row.get("related_peer_ids",[]))
    related.update(related_message_peers(row.get("message",{})))
    return sorted(related)


def update_projection(update):
    if not isinstance(update,dict):
        raise TelyxError("bot_actor_update_unconfirmed")
    uid=require_id(update.get("update_id"),"bot_actor_update_unconfirmed")
    kinds=[key for key in update if key!="update_id"]
    if len(kinds)!=1 or not isinstance(update[kinds[0]],dict):
        raise TelyxError("bot_actor_update_unconfirmed")
    kind=kinds[0];value=update[kind]
    # A raw-object digest binds this observation to the exact native queue
    # item without persisting the raw object or its credentials. The ID
    # sequence can restart after Telegram's documented idle period.
    row={"update_id":uid,"kind":kind,"update_key":digest(update),"basis":"native_update_projection"}
    related=set()
    if kind in MESSAGE_UPDATES:
        row["message"]=message_projection(value)
        related.add(row["message"]["chat_id"])
        if row["message"].get("thread_peer_id") is not None:
            related.add(row["message"]["thread_peer_id"])
    elif kind=="callback_query":
        row["callback_query_id"]=value.get("id")
        if not isinstance(row["callback_query_id"],str) or not row["callback_query_id"]:
            raise TelyxError("bot_actor_callback_unconfirmed")
        row["sender_id"]=user_id(value.get("from"))
        related.add(row["sender_id"])
        if isinstance(value.get("message"),dict):
            row["message"]=message_projection(value["message"])
            related.add(row["message"]["chat_id"])
            if row["message"].get("thread_peer_id") is not None:
                related.add(row["message"]["thread_peer_id"])
        if isinstance(value.get("data"),str):
            row["callback_data"]=value["data"]
        if isinstance(value.get("inline_message_id"),str):
            row["inline_message_id"]=value["inline_message_id"]
    elif kind=="managed_bot":
        row["owner_id"]=user_id(value.get("user"))
        row["managed_bot_id"]=user_id(value.get("bot"))
        related.update((row["owner_id"],row["managed_bot_id"]))
    elif kind=="business_connection":
        row.update(business_projection(value,value.get("id")))
        related.update((row["owner_id"],row["user_chat_id"]))
    elif kind in ("my_chat_member","chat_member","chat_join_request","message_reaction","message_reaction_count",
                  "deleted_business_messages","chat_boost","removed_chat_boost","stopped_message_generation"):
        row.update(chat_projection(value.get("chat")))
        related.add(row["chat_id"])
        row.update(native_fields(value,{"date":int}))
        if isinstance(value.get("from"),dict):
            row["sender_id"]=user_id(value["from"])
            related.add(row["sender_id"])
        if kind in ("my_chat_member","chat_member"):
            member=member_state(value.get("new_chat_member"))
            row.update(participant_id=member["user_id"],status=member["status"],new_member=member)
            related.add(row["participant_id"])
            if "old_chat_member" in value:
                previous=member_state(value["old_chat_member"])
                if previous["user_id"]!=member["user_id"]:
                    raise TelyxError("bot_actor_member_identity_mismatch")
                row["old_member"]=previous
            row.update(native_fields(value,{"via_join_request":bool,"via_chat_folder_invite_link":bool}))
        if kind in ("my_chat_member","chat_member","chat_join_request") and "invite_link" in value:
            row["invite"]=invite_metadata(value["invite_link"])
            if "creator_id" in row["invite"]:
                related.add(row["invite"]["creator_id"])
        if kind=="chat_join_request":
            row.update(native_fields(value,{"query_id":str,"user_chat_id":int}))
            if "user_chat_id" in row:
                related.add(require_id(row["user_chat_id"]))
        if kind=="message_reaction":
            row["message_id"]=require_id(value.get("message_id"))
            row["old_reaction"]=reaction_list(value.get("old_reaction"))
            row["new_reaction"]=reaction_list(value.get("new_reaction"))
            if value.get("user") is not None:
                row["sender_id"]=user_id(value["user"]);related.add(row["sender_id"])
            if value.get("actor_chat") is not None:
                row["actor_chat_id"]=chat_projection(value["actor_chat"])["chat_id"]
                related.add(row["actor_chat_id"])
        if kind=="message_reaction_count":
            row["message_id"]=require_id(value.get("message_id"))
            counts=value.get("reactions")
            if not isinstance(counts,list):
                raise TelyxError("bot_actor_reaction_unconfirmed")
            row["reactions"]=[]
            for item in counts:
                if (not isinstance(item,dict) or type(item.get("total_count")) is not int
                        or item["total_count"]<0):
                    raise TelyxError("bot_actor_reaction_unconfirmed")
                row["reactions"].append({"reaction":reaction_choice(item.get("type")),
                                         "total_count":item["total_count"]})
        if kind=="deleted_business_messages":
            row["business_connection_id"]=value.get("business_connection_id")
            row["message_ids"]=[require_id(mid) for mid in value.get("message_ids",[])]
        if kind in ("chat_boost","removed_chat_boost"):
            boost=value.get("boost") if kind=="chat_boost" else value
            row.update(native_fields(boost,{"boost_id":str,"add_date":int,"expiration_date":int,"remove_date":int}))
            row["source"]=boost_source(boost.get("source"))
            if "user_id" in row["source"]:
                related.add(row["source"]["user_id"])
        if kind=="stopped_message_generation":
            row.update(native_fields(value,{"draft_id":int}))
            if "draft_id" not in row:
                raise TelyxError("bot_actor_update_unconfirmed")
            if "message_thread_id" in value:
                row["topic_id"]=require_id(value["message_thread_id"])
    elif kind in ("shipping_query","pre_checkout_query","purchased_paid_media","widget_query","shared_widget_query"):
        row["sender_id"]=user_id(value.get("from"))
        related.add(row["sender_id"])
        row.update(native_fields(value,{"id":str,"currency":str,"total_amount":int,"inline_message_id":str,
                                        "chat_type":str,"widget_id":str}))
        if kind=="purchased_paid_media" and (not isinstance(value.get("paid_media_payload"),str) or not value["paid_media_payload"]):
            raise TelyxError("bot_actor_paid_media_purchase_unconfirmed")
        row.update(private_refs(value,("invoice_payload","shipping_address","order_info",
                                      "shipping_option_id","paid_media_payload","data","chat_instance")))
        if value.get("chat") is not None:
            row.update(chat_projection(value["chat"]));related.add(row["chat_id"])
        if "message_id" in value:
            row["message_id"]=require_id(value["message_id"])
        if kind in ("widget_query","shared_widget_query"):
            row["query_type"]=native_fields(value.get("type"),{"type":str})
            row.update(private_refs(value,("type",)))
    elif kind=="subscription":
        row["sender_id"]=user_id(value.get("user"));related.add(row["sender_id"])
        row.update(native_fields(value,{"state":str}))
        row.update(private_refs(value,("invoice_payload",)))
    elif kind=="poll":
        row["poll"]=poll_projection(value)
    elif kind=="poll_answer":
        if not isinstance(value.get("poll_id"),str) or not isinstance(value.get("option_ids"),list):
            raise TelyxError("bot_actor_poll_answer_unconfirmed")
        row["poll_id"]=value["poll_id"]
        row["option_ids"]=[require_id(i+1)-1 for i in value["option_ids"] if type(i) is int]
        if len(row["option_ids"])!=len(value["option_ids"]):
            raise TelyxError("bot_actor_poll_answer_unconfirmed")
        if value.get("user") is not None:
            row["sender_id"]=user_id(value["user"])
            related.add(row["sender_id"])
        if value.get("voter_chat") is not None:
            row["voter_chat_id"]=chat_projection(value["voter_chat"])["chat_id"]
            related.add(row["voter_chat_id"])
    elif kind in ("inline_query","chosen_inline_result"):
        row["sender_id"]=user_id(value.get("from"))
        related.add(row["sender_id"])
        for key in ("id","query","offset","chat_type","result_id","inline_message_id"):
            if isinstance(value.get(key),str):
                row[key]=value[key]
    elif isinstance(value.get("from"),dict):
        row["sender_id"]=user_id(value["from"])
        related.add(row["sender_id"])
        row["metadata_only"]=True
    else:
        row["metadata_only"]=True
    related.update(related_message_peers(row.get("message",{})))
    row["related_peer_ids"]=sorted(related)
    return row


class BotActor:
    def __init__(self,lifecycle):
        self.lifecycle=lifecycle
        self.core=lifecycle.core
        # Serialize getUpdates across aliases of the same actual network/bot
        # selector, independently of ordinary bot operations.
        self.poll_locks={}

    def poll_lock(self,req):
        from .lifecycle import username_key
        key=(req.network,username_key(self.lifecycle.target(req).username))
        return self.poll_locks.setdefault(key,asyncio.Lock())

    def authorize(self,req,method,*ids):
        self.core.guard_evidence(req)
        self.core.authority.check(req,method)
        for mid in ids:
            self.core.authority.check(req,method,marked_id=mid)

    def input_ids(self,req):
        return [mid for mid in (getattr(req,"chat_id",None),getattr(req,"source_chat_id",None),
                                getattr(req,"user_id",None),getattr(req,"sender_id",None),getattr(req,"receiver_user_id",None),
                                getattr(req,"managed_bot_id",None),*getattr(req,"added_user_ids",[]))
                if mid is not None]

    async def business(self,req,method,api,connection_id):
        value=business_projection(await api.call("getBusinessConnection",business_connection_id=connection_id),connection_id)
        self.authorize(req,method,value["owner_id"],value["user_chat_id"])
        return value

    async def fetch_updates(self,req,api,*,limit=None,wait=0):
        # No offset, subscription change or webhook removal.
        params={}
        selected=limit if limit is not None else getattr(req,"limit",None)
        if selected is not None:
            params["limit"]=selected
        if wait:
            params["timeout"]=wait
        return await api.call("getUpdates",**params)

    async def updates(self,req,method,api,*,limit=None):
        return await self.project_updates(req,method,api,await self.fetch_updates(req,api,limit=limit))

    async def project_updates(self,req,method,api,result):
        if not isinstance(result,list):
            raise TelyxError("bot_actor_updates_unconfirmed")
        seen=set();rows=[];filtered=False;connections={}
        for update in result:
            row=update_projection(update)
            if row["update_id"] in seen:
                raise TelyxError("bot_actor_updates_unconfirmed")
            seen.add(row["update_id"])
            try:
                if row["kind"] in ("poll","poll_answer"):
                    poll_id=row.get("poll_id") or row.get("poll",{}).get("poll_id")
                    context=self.core.journal.bot_poll_context(encode([req.network,req.account,req.target]),poll_id)
                    if context is None:
                        self.core.authority.check_peer_result(req,method,None)
                        # Unbound poll evidence must not become peer-scoped
                        # merely because the voter happens to be granted.
                        row["related_peer_ids"]=[]
                        row["poll_context_unverified"]=True
                    else:
                        row["related_peer_ids"]=sorted(set(row["related_peer_ids"])|set(context))
                self.authorize(req,method,*row["related_peer_ids"])
                if not row["related_peer_ids"]:
                    self.core.authority.check_peer_result(req,method,None)
                connection=row.get("business_connection_id") or row.get("message",{}).get("business_connection_id")
                if connection and row["kind"]!="business_connection":
                    if connection not in connections:
                        connections[connection]=await self.business(req,method,api,connection)
                    business=connections[connection]
                    self.authorize(req,method,business["owner_id"],business["user_chat_id"])
                    row["related_peer_ids"]=sorted(set(row["related_peer_ids"])|{business["owner_id"],business["user_chat_id"]})
            except TelyxError as exc:
                if exc.details["kind"] not in ("authority_peer_denied","authority_peer_unverified"):
                    raise
                filtered=True
                continue
            rows.append(row)
        return {"updates":rows,"peer_selection_partial":filtered,"acknowledged":False,
                "metadata_only_count":sum(row.get("metadata_only",False) for row in rows),
                "complete":False,"basis":"native_unconfirmed_update_page"}

    async def read_updates(self,method,req,session):
        account_lock,bot_lock=self.lifecycle.locks(req,session)
        # All queue observations and acknowledgement calls take this lock
        # first. A waiting read does not hold account/bot mutation locks.
        async with self.poll_lock(req):
            async with account_lock,bot_lock:
                self.authorize(req,method)
                token,api,bot=await self.lifecycle.existing(req,session)
                scope=encode([req.network,req.account,req.target])
                identity=self.core.journal.recorded_identity(scope,verified=True)
                if not req.wait_seconds:
                    native=await self.fetch_updates(req,api)
                    return await self.capture_page(method,req,api,bot,token,scope,native)
            native=await self.fetch_updates(req,api,wait=req.wait_seconds)
            async with account_lock,bot_lock:
                self.authorize(req,method)
                current_token,current_api,current_bot=await self.lifecycle.existing(req,session)
                if (current_token!=token or current_bot!=bot or
                        self.core.journal.recorded_identity(scope,verified=True)!=identity):
                    raise TelyxError("bot_actor_identity_changed")
                return await self.capture_page(method,req,current_api,bot,token,scope,native)

    async def capture_page(self,method,req,api,bot,token,scope,native,*,transport="polling"):
        result=await self.project_updates(req,method,api,native)
        rows=self.project(result["updates"],token)
        for row in rows:
            row["capture_transport"]=transport
        for row in rows:
            self.authorize(req,method,*row["related_peer_ids"])
            if not row["related_peer_ids"]:
                self.core.authority.check_peer_result(req,method,None)
        if method=="bot_actor_updates_capture":
            records=self.core.journal.capture_bot_updates(scope,rows)
            result.update(updates=[{**record["update"],"event_seq":record["seq"]} for record in records],
                          update_keys=[record["update_key"] for record in records],
                          basis="durable_native_update_projection")
            if transport=="polling" and result["update_keys"] and not result["peer_selection_partial"]:
                result.update(self.core.journal.bot_ack_plan(scope,bot["bot_id"],result["update_keys"]))
        result["metadata_only_count"]=sum(row.get("metadata_only",False) for row in result["updates"])
        related=sorted({mid for row in result["updates"] for mid in update_related_peers(row)})
        for row in result["updates"]:
            if not update_related_peers(row):
                self.core.authority.check_peer_result(req,method,None)
        self.authorize(req,method,*related)
        return self.project({**bot,**result,"affected_peer_ids":related},token)

    async def matched_capture(self,method,req,session,stamp):
        result=await self.core.observations.track(self._matched_capture(method,req,session,stamp))
        self.authorize(req,method)
        event=result["matched_event"]
        self.core.authority.check_event(req,method,event)
        if event["identity"]!=self.core.journal.recorded_identity(
                encode([req.network,req.account,req.target]),verified=True):
            raise TelyxError("bot_actor_identity_changed")
        return result

    async def _matched_capture(self,method,req,session,stamp):
        # Match scoped durable evidence, not a guessed position in a native
        # unacknowledged page. A recovered step keeps its original deadline.
        wait=req.wait_match
        start=datetime.fromisoformat(stamp).timestamp()
        loop=asyncio.get_running_loop()
        deadline=loop.time()+max(0.0,wait.timeout_seconds-max(0.0,time.time()-start))
        scope=encode([req.network,req.account,req.target])
        query=Events(network=req.network,account=req.account,target=req.target,after=wait.after,limit=1)
        pages=0
        partial=False
        scanned=0
        while not self.core.observations.stopping.is_set():
            self.authorize(req,method)
            identity=self.core.journal.recorded_identity(scope)
            rows,scanned,_,_=await self.core.observations.scan(query,method,matches=lambda event:
                identity is not None and event["identity"]==identity and event.get("kind")=="bot_update"
                and datetime.fromisoformat(event["observed_at"]).timestamp()-start<=wait.timeout_seconds
                and wait.matches(event))
            if rows:
                event=rows[0]
                self.authorize(req,method)
                self.core.authority.check_event(req,method,event)
                if event["identity"]!=self.core.journal.recorded_identity(scope,verified=True):
                    raise TelyxError("bot_actor_identity_changed")
                row=event["update"]
                related=update_related_peers(row)
                return {"matched_event":event,"updates":[{**row,"event_seq":event["seq"]}],
                        "update_keys":[event["update_key"]],"affected_peer_ids":related,
                        "acknowledged":False,"complete":False,"peer_selection_partial":partial,
                        "basis":"matched_durable_native_update"}
            remaining=deadline-loop.time()
            if remaining<=0:
                raise TelyxError("bot_actor_update_timeout",stage="wait_match",after=wait.after,
                    timeout_seconds=wait.timeout_seconds,native_pages=pages,scanned=scanned,
                    peer_selection_partial=partial,complete=False)
            # A retained nonmatching queue head can return immediately.
            # Pause between polls, not between capture and match.
            if pages:
                try:
                    await asyncio.wait_for(self.core.observations.stopping.wait(),min(0.2,remaining))
                except TimeoutError:
                    pass
                remaining=deadline-loop.time()
                if remaining<=0 or self.core.observations.stopping.is_set():
                    continue
            # Preserve the existing queue lock and native transport drain.
            poll=req.model_copy(update={"wait_seconds":min(req.wait_seconds,int(remaining))})
            timeout=asyncio.timeout_at(deadline)
            try:
                async with timeout:
                    await session.connect()
                    page=await self.read_updates(method,poll,session)
                pages+=1
                partial=partial or page["peer_selection_partial"]
            except TimeoutError:
                if not timeout.expired():
                    raise
        raise TelyxError("core_stopping",stage="wait_match")

    async def read(self,method,req,session,*,stamp=None):
        self.authorize(req,method,*self.input_ids(req))
        if method=="bot_actor_updates_capture" and req.wait_match is not None:
            return await self.matched_capture(method,req,session,stamp if stamp is not None else now())
        await session.connect()
        if method in ("bot_actor_updates_peek","bot_actor_updates_capture"):
            return await self.read_updates(method,req,session)
        account_lock,bot_lock=self.lifecycle.locks(req,session)
        async with account_lock,bot_lock:
            token,api,bot=await self.lifecycle.existing(req,session)
            self.authorize(req,method,*self.input_ids(req))
            if method=="bot_actor_identity":
                value=await self.lifecycle.verified_bot_info(api,self.lifecycle.target(req),bot["bot_id"])
                from .bot_settings import feature_values
                result={**{k:v for k,v in value.items() if k in ("id","username","first_name","is_bot")},
                        **feature_values(value)}
                if isinstance(value.get("active_usernames"),list) and all(isinstance(x,str) for x in value["active_usernames"]):
                    result["active_usernames"]=value["active_usernames"]
            elif method=="bot_actor_chat_read":
                result=chat_projection(await api.call("getChat",chat_id=req.chat_id),req.chat_id)
            elif method=="bot_actor_member_read":
                value=await api.call("getChatMember",chat_id=req.chat_id,user_id=req.user_id)
                if not isinstance(value,dict) or user_id(value.get("user"))!=req.user_id or not isinstance(value.get("status"),str):
                    raise TelyxError("bot_actor_member_unconfirmed")
                result={"chat_id":req.chat_id,**member_state(value)}
            elif method=="bot_actor_business_read":
                result=await self.business(req,method,api,req.business_connection_id)
            elif method in ("bot_actor_stars_balance","bot_actor_stars_transactions","bot_actor_paid_media_purchase_read"):
                from .bot_commerce import read_commerce
                result=await read_commerce(self,method,req,api)
            elif method=="managed_bot_access_read":
                result=access_projection(await api.call("getManagedBotAccessSettings",user_id=req.managed_bot_id))
                self.authorize(req,method,*result["added_user_ids"])
                result["managed_bot_id"]=req.managed_bot_id
            else:
                raise TelyxError("unknown_bot_actor_method")
            related=set(self.input_ids(req))|set(result.get("affected_peer_ids",[]))
            if method=="bot_actor_business_read":
                related.update((result["owner_id"],result["user_chat_id"]))
            elif method=="managed_bot_access_read":
                related.update(result["added_user_ids"])
            self.authorize(req,method,*related)
            return self.project({**bot,**result,"affected_peer_ids":sorted(related)},token)

    @staticmethod
    def project(result,token):
        return redact_json(redact_projected_links(result),known_tokens=(token,))

    async def observed(self,req,method,api,scope):
        if getattr(req,"update_key",None) is not None:
            record=self.core.journal.bot_update(scope,req.update_key)
            return [{**record["update"],"related_peer_ids":update_related_peers(record["update"])}] if record is not None else []
        return (await self.updates(req,method,api))["updates"]

    def business_message_evidence(self,req,method,scope):
        if req.source_update_key is not None:
            record=self.core.journal.bot_update(scope,req.source_update_key)
            update=(record or {}).get("update",{})
            row=update.get("message",{})
            affected=update.get("related_peer_ids",[])
            if update.get("kind") not in ("business_message","edited_business_message"):
                raise TelyxError("bot_actor_business_message_unconfirmed",effect_dispatched=False)
        else:
            record=self.core.journal.lookup(req.source_operation_id,scope)
            row=(record or {}).get("result") or {}
            intent=(record or {}).get("intent") or {}
            if (record is None or record.get("outcome")!="confirmed"
                    or record.get("identity")!=self.core.journal.recorded_identity(scope,verified=True)
                    or intent.get("action") not in ("bot_actor_send","bot_actor_send_media","bot_actor_send_payload",
                        "bot_actor_send_album","bot_actor_edit_media","bot_actor_paid_media_send","bot_actor_rich_send","bot_actor_rich_edit",
                        "bot_actor_live_photo_send","bot_actor_live_photo_edit",
                        "bot_actor_poll_send","bot_actor_edit","bot_actor_caption_set","bot_actor_keyboard_set")):
                raise TelyxError("bot_actor_business_message_unconfirmed",effect_dispatched=False)
            self.core.authority.check_related_evidence(req,method,intent["action"],row,intent,record.get("progress"))
            affected=row.get("affected_peer_ids",[])
            if intent["action"]=="bot_actor_send_album":
                matches=[item for item in row.get("messages",[]) if item.get("message_id")==req.message_id]
                if len(matches)!=1:
                    raise TelyxError("bot_actor_business_message_unconfirmed",effect_dispatched=False)
                row=matches[0]
        if (row.get("business_connection_id")!=req.business_connection_id or row.get("chat_id")!=req.chat_id
                or row.get("message_id")!=req.message_id):
            raise TelyxError("bot_actor_business_message_unconfirmed",effect_dispatched=False)
        self.authorize(req,method,*affected)
        return affected

    async def prepare(self,method,req,session,*,progress):
        self.authorize(req,method,*self.input_ids(req))
        await session.connect()
        _,_,bot=await self.lifecycle.existing(req,session)
        expected=bot["bot_id"]
        expected_entities=text_entities(req.entities) if hasattr(req,"entities") else None
        scope=encode([req.network,req.account,req.target])
        files=req.files if method=="bot_actor_send_album" else [req.media] if method in (
            "bot_actor_send_media","bot_actor_edit_media") else []
        if files:
            entities=[text_entities(item.entities) for item in files]
            expected_entities=entities if method=="bot_actor_send_album" else entities[0]
            if any(item.artifact is not None for item in files):
                store=self.core.artifacts(Scope(network=req.network,account=req.account,target=req.target),scope)
                for item in files:
                    item.attach_store(store)
        expected_markup=markup(req)
        if getattr(req,"reply_quote",None) is not None:
            text_entities(req.reply_quote.entities)
        content=ContentFiles(uploads=method not in ("bot_actor_inline_edit","bot_actor_draft_send"),
                             urls=method!="bot_actor_draft_send")
        prepared={}
        if method=="bot_actor_paid_media_send":
            prepared["paid_media"]=[content.media(item.type,item.source) for item in req.media]
        rich=getattr(req,"rich_message",None)
        if rich is not None:
            if method=="bot_actor_inline_edit":
                content.allow_urls=False
            prepared["rich_message"]=content.rich(rich)
        if method in ("bot_actor_inline_edit","bot_actor_ephemeral_edit") and req.media is not None:
            media=content.media(req.media.type,req.media.source)
            if req.media.caption is not None:
                media["caption"]=req.media.caption
            if req.media.entities is not None:
                media["caption_entities"]=text_entities(req.media.entities)
            prepared["media"]=media
        if method in ("bot_actor_live_photo_send","bot_actor_live_photo_edit"):
            prepared.update(photo=content.source(req.photo),video=content.source(req.video))
        if any(item.artifact is not None for _,item in content.files):
            store=self.core.artifacts(Scope(network=req.network,account=req.account,target=req.target),scope)
            for _,item in content.files:
                item.attach_store(store)
        if method=="bot_actor_send_payload":
            bot_payload_arguments(req.payload)
        if method=="bot_actor_inline_answer":
            prepared["inline_results"]=[inline_result(item) for item in
                (req.articles if req.articles is not None else req.results)]
        elif method=="bot_actor_guest_answer":
            prepared["guest_result"]=inline_result(req.result)
        intent={"action":method,"username":bot["username"].casefold(),
                "bot_actor_id":expected,"affected_peer_ids":sorted(set(self.input_ids(req))),
                "parameters_sha256":digest(req.model_dump(mode="json",exclude={"operation_id"}))}
        def direct_topic_peer():
            topic=getattr(req,"direct_messages_topic_id",None)
            if topic is None:
                return None
            user=None
            if req.direct_messages_update_key is not None:
                record=self.core.journal.bot_update(scope,req.direct_messages_update_key)
                row=(record or {}).get("update",{}).get("message",{})
                if row.get("chat_id")!=req.chat_id or row.get("direct_messages_topic_id")!=topic:
                    raise TelyxError("bot_actor_direct_topic_not_observed",effect_dispatched=False)
                user=row.get("thread_peer_id")
            self.core.authority.check_peer_result(req,method,user)
            return user

        if getattr(req,"direct_messages_topic_id",None) is not None:
            intent["direct_messages_topic_id"]=req.direct_messages_topic_id
            intent["direct_topic_thread_peer_id"]=direct_topic_peer()
        if method=="bot_actor_widget_edit":
            intent["shared_public_data_effect_possible"]=req.public_data is not None
        if content.files:
            intent["content_files"]=[{"field":field,
                "artifact":item.artifact.model_dump() if item.artifact is not None else None,
                "content_sha256":item.content_ref.sha256,"content_size":item.content_ref.size}
                for field,item in content.files]
        if files:
            def evidence(item):
                return {"artifact":item.artifact.model_dump() if item.artifact is not None else None,
                        "content_sha256":item.content_ref.sha256,"content_size":item.content_ref.size}
            if method=="bot_actor_send_album":
                intent["files"]=[{**evidence(item),"media_kind":item.media_kind} for item in files]
            else:
                intent.update(evidence(files[0]))
        if method=="bot_actor_updates_ack":
            intent["update_keys"]=list(req.update_keys)
        for field in ("update_key","source_update_key","source_operation_id","direct_messages_update_key"):
            if getattr(req,field,None) is not None:
                intent[field]=getattr(req,field)

        async def invoke():
            account_lock,bot_lock=self.lifecycle.locks(req,session)
            observes_queue=method=="bot_actor_updates_ack" or (method in
                ("bot_actor_answer_callback","bot_actor_inline_answer","bot_actor_inline_callback")
                and getattr(req,"update_key",None) is None)
            # Queue operations use the same order as read_updates, while
            # retained-key callback/inline actions need no getUpdates lock.
            async with (self.poll_lock(req) if observes_queue else nullcontext()),account_lock,bot_lock:
                self.authorize(req,method,*self.input_ids(req))
                token,api,actor=await self.lifecycle.existing(req,session)
                if actor["bot_id"]!=expected:
                    raise TelyxError("bot_actor_identity_changed")
                affected=set(self.input_ids(req))
                destination=getattr(req,"destination_bot_username",None)
                if destination is not None:
                    # Username is a transport selector, never the authority
                    # or durable identity. Resolve on the same network
                    # immediately before the explicit native send.
                    resolved=await session.resolve_native_peer(username=destination)
                    if (resolved.identity.marked_id!=req.chat_id or resolved.identity.kind!="bot"
                            or resolved.identity.representation!="full"
                            or destination.lstrip("@").casefold() not in resolved.active_usernames):
                        raise TelyxError("bot_actor_destination_identity_mismatch",effect_dispatched=False)
                    self.authorize(req,method,resolved.identity.marked_id)
                expected_thread=direct_topic_peer()
                if expected_thread!=intent.get("direct_topic_thread_peer_id"):
                    raise TelyxError("bot_actor_direct_topic_identity_changed",effect_dispatched=False)
                if expected_thread is not None:
                    affected.add(expected_thread)
                business=None
                if getattr(req,"business_connection_id",None) is not None:
                    business=await self.business(req,method,api,req.business_connection_id)
                    affected.update((business["owner_id"],business["user_chat_id"]))
                    if not business["is_enabled"]:
                        raise TelyxError("bot_actor_business_connection_disabled")
                if method=="managed_bot_access_set":
                    before=access_projection(await api.call("getManagedBotAccessSettings",user_id=req.managed_bot_id))
                    affected.update(before["added_user_ids"])
                if method=="bot_actor_business_message_delete":
                    affected.update(self.business_message_evidence(req,method,scope))
                if method in ("bot_actor_join_query_answer","bot_actor_join_query_webapp"):
                    candidates=await self.observed(req,method,api,scope)
                    matches=[row for row in candidates if row["kind"]=="chat_join_request"
                             and row.get("chat_id")==req.chat_id and row.get("sender_id")==req.user_id
                             and isinstance(row.get("query_id"),str) and row["query_id"]]
                    if len(matches)!=1:
                        raise TelyxError("bot_actor_join_query_not_observed",effect_dispatched=False)
                    affected.update(matches[0]["related_peer_ids"])
                    prepared["join_query_id"]=matches[0]["query_id"]
                if method=="bot_actor_answer_callback":
                    candidates=await self.observed(req,method,api,scope)
                    matches=[row for row in candidates if row["kind"]=="callback_query"
                             and row.get("callback_query_id")==req.callback_query_id
                             and row.get("message",{}).get("chat_id")==req.chat_id
                             and row.get("message",{}).get("message_id")==req.message_id
                             and "ephemeral_message_id" not in row.get("message",{})]
                    if len(matches)!=1:
                        raise TelyxError("bot_actor_callback_not_observed")
                    affected.update(matches[0]["related_peer_ids"])
                if method in ("bot_actor_inline_answer","bot_actor_inline_callback"):
                    candidates=await self.observed(req,method,api,scope)
                    if method=="bot_actor_inline_answer":
                        matches=[row for row in candidates if row["kind"]=="inline_query"
                                 and row.get("id")==req.query_id and row.get("sender_id")==req.sender_id]
                    else:
                        matches=[row for row in candidates if row["kind"]=="callback_query"
                                 and row.get("callback_query_id")==req.callback_query_id
                                 and row.get("inline_message_id")==req.inline_message_id
                                 and row.get("sender_id")==req.sender_id]
                    if len(matches)!=1:
                        raise TelyxError("bot_actor_inline_query_not_observed",effect_dispatched=False)
                    affected.update(matches[0]["related_peer_ids"])
                if method in ("bot_actor_guest_answer","bot_actor_inline_edit","bot_actor_inline_widget_edit"):
                    editing=method!="bot_actor_guest_answer"
                    if editing:
                        # Keep the existing unknown-destination authority even
                        # when an acknowledged guest answer supplies the ID.
                        self.core.authority.check_peer_result(req,method,None)
                    if editing and req.source_operation_id is not None:
                        record=self.core.journal.lookup(req.source_operation_id,scope)
                        row=(record or {}).get("result") or {}
                        source_intent=(record or {}).get("intent") or {}
                        if (record is None or record.get("outcome")!="confirmed"
                                or record.get("identity")!=self.core.journal.recorded_identity(scope,verified=True)
                                or source_intent.get("action")!="bot_actor_guest_answer"
                                or source_intent.get("bot_actor_id")!=expected
                                or row.get("inline_message_id")!=req.inline_message_id):
                            raise TelyxError("bot_actor_guest_answer_unconfirmed",effect_dispatched=False)
                        self.core.authority.check_related_evidence(req,method,source_intent["action"],
                            row,source_intent,record.get("progress"))
                        affected.update(row.get("affected_peer_ids",[]))
                    else:
                        candidates=await self.observed(req,method,api,scope)
                        if not editing:
                            matches=[row for row in candidates if row["kind"]=="guest_message"
                                     and row.get("message",{}).get("guest_query_id")==req.guest_query_id
                                     and row.get("message",{}).get("chat_id")==req.chat_id]
                        else:
                            matches=[row for row in candidates if row["kind"] in ("chosen_inline_result","callback_query")
                                     and row.get("inline_message_id")==req.inline_message_id
                                     and row.get("sender_id")==req.sender_id]
                        if len(matches)!=1:
                            raise TelyxError("bot_actor_query_not_observed",effect_dispatched=False)
                        affected.update(matches[0]["related_peer_ids"])
                # Ephemeral replies use the callback sender, not an untrusted
                # numeric chat guess. The existing peer authority applies to
                # every observed identity and to an unknown inline destination.
                ephemeral_route={}
                if method in ("bot_actor_ephemeral_send","bot_actor_ephemeral_callback"):
                    if req.callback_query_id is not None:
                        candidates=await self.observed(req,method,api,scope)
                        matches=[row for row in candidates if row["kind"]=="callback_query"
                                 and row.get("callback_query_id")==req.callback_query_id]
                        if len(matches)!=1:
                            raise TelyxError("bot_actor_callback_not_observed",effect_dispatched=False)
                        match=matches[0]
                        message=match.get("message",{})
                        sender=match.get("sender_id")
                        chat=message.get("chat_id")
                        if (type(sender) is not int or
                                req.receiver_user_id is not None and req.receiver_user_id!=sender or
                                req.chat_id is not None and chat is not None and req.chat_id!=chat):
                            raise TelyxError("bot_actor_ephemeral_scope_mismatch",effect_dispatched=False)
                        if method=="bot_actor_ephemeral_callback" and (
                                chat!=req.chat_id or message.get("ephemeral_message_id")!=req.ephemeral_message_id
                                or message.get("receiver_user_id")!=req.receiver_user_id):
                            raise TelyxError("bot_actor_ephemeral_scope_mismatch",effect_dispatched=False)
                        if method=="bot_actor_ephemeral_send" and req.replace_callback_query_message and "ephemeral_message_id" in message:
                            raise TelyxError("provider_ephemeral_edit_required",effect_dispatched=False)
                        if chat is None:
                            self.core.authority.check_peer_result(req,method,None)
                        ephemeral_route={"receiver_user_id":sender,"chat_id":chat}
                        affected.update(match["related_peer_ids"])
                    else:
                        ephemeral_route={"receiver_user_id":req.receiver_user_id,"chat_id":req.chat_id}
                if method=="bot_actor_pre_checkout_answer":
                    candidates=await self.observed(req,method,api,scope)
                    matches=[row for row in candidates if row["kind"]=="pre_checkout_query"
                             and row.get("sender_id")==req.sender_id
                             and row.get("currency")==req.currency
                             and row.get("total_amount")==req.total_amount
                             and row.get("invoice_payload_sha256")==req.invoice_payload_sha256
                             and isinstance(row.get("id"),str) and row["id"]]
                    if len(matches)!=1:
                        raise TelyxError("bot_actor_pre_checkout_not_observed",effect_dispatched=False)
                    affected.update(matches[0]["related_peer_ids"])
                    prepared["pre_checkout_query_id"]=matches[0]["id"]
                if method=="bot_actor_widget_answer":
                    candidates=await self.observed(req,method,api,scope)
                    matches=[row for row in candidates if row["kind"] in ("widget_query","shared_widget_query")
                             and row.get("id")==req.widget_query_id and row.get("sender_id")==req.sender_id]
                    if len(matches)!=1:
                        raise TelyxError("bot_actor_widget_query_not_observed",effect_dispatched=False)
                    affected.update(matches[0]["related_peer_ids"])
                if method=="bot_actor_shared_widget_edit" or (method=="bot_actor_widget_edit" and req.public_data is not None):
                    # Public shared data can affect messages in other chats.
                    self.core.authority.check_peer_result(req,method,None)
                if method=="bot_actor_updates_ack":
                    # Revalidate the native prefix under the same actor lock.
                    # A caller must explicitly own polling; no subscription
                    # change, negative offset, or implicit queue takeover.
                    records=[self.core.journal.bot_update(scope,key) for key in req.update_keys]
                    if any(record is None for record in records):
                        raise TelyxError("bot_actor_update_not_captured",effect_dispatched=False)
                    for record in records:
                        related=update_related_peers(record["update"])
                        if not related:
                            self.core.authority.check_peer_result(req,method,None)
                        affected.update(related)
                    self.authorize(req,method,*affected)
                    batch=await self.updates(req,method,api,limit=len(req.update_keys))
                    current=batch["updates"]
                    if batch["peer_selection_partial"] or [row["update_key"] for row in current]!=req.update_keys:
                        raise TelyxError("bot_actor_queue_prefix_changed",effect_dispatched=False)
                    ids=[row["update_id"] for row in current]
                    if ids!=sorted(set(ids)):
                        raise TelyxError("bot_actor_queue_order_unconfirmed",effect_dispatched=False)
                    affected.update(mid for row in current for mid in row["related_peer_ids"])
                    self.authorize(req,method,*affected)
                    offset=ids[-1]+1
                    progress({"stage":ACK_SUBMISSION_STAGE,
                        "offset":offset,"bot_actor_id":expected,"affected_peer_ids":sorted(affected)})
                    # The provider may acknowledge upon receiving this
                    # request, even if the response is subsequently lost.
                    result=await api.call("getUpdates",offset=offset)
                    if not isinstance(result,list) or any(not isinstance(row,dict) or
                            type(row.get("update_id")) is not int or row["update_id"]<offset for row in result):
                        raise TelyxError("bot_actor_queue_ack_unconfirmed")
                    self.authorize(req,method,*affected)
                    return self.project({**actor,"acknowledged":True,"update_keys":req.update_keys,
                        "offset":offset,"acknowledged_count":len(ids),"next_page_pending":bool(result),
                        "complete":False,"basis":"native_queue_offset_acknowledgement",
                        "affected_peer_ids":sorted(affected)},token)
                self.authorize(req,method,*affected)
                if method not in COMMERCE_MUTATIONS | INTERACTIVE_MUTATIONS:
                    self.core.journal.progress(req.operation_id,{"stage":"bot_actor_prepared",
                        "bot_actor_id":expected,"affected_peer_ids":sorted(affected)})
                if method in MEMBERSHIP_MUTATIONS:
                    prepared["membership_affected_peer_ids"]=sorted(affected)
                # A provider success is a native acknowledgement, not an
                # independent getMessage readback (Bot API has no such RPC).
                try:
                    def record_media_ack(rows):
                        for row in rows:
                            if expected_thread is not None and row.get("thread_peer_id") not in (None,expected_thread):
                                raise TelyxError("bot_actor_direct_topic_user_mismatch")
                            if "ephemeral_message_id" in row:
                                affected.update(related_message_peers(row))
                            if row.get("thread_peer_id") is not None:
                                affected.add(row["thread_peer_id"])
                        self.authorize(req,method,*affected)
                        self.core.journal.progress(req.operation_id,self.project({"stage":"native_bot_media_ack",
                            "bot_actor_id":expected,"affected_peer_ids":sorted(affected),
                            "messages":[{k:row[k] for k in ("chat_id","message_id","media_group_id",
                                "topic_id","business_connection_id","thread_peer_id","direct_messages_topic_id",
                                "receiver_user_id","ephemeral_message_id") if k in row}
                                for row in rows]},token))
                    def record_submission(stage):
                        progress({"stage":stage,"bot_actor_id":expected,
                                  "affected_peer_ids":sorted(affected)})
                    result=await self.effect(method,req,api,actor,business,expected_entities,expected_markup,
                                             record_media_ack,content,prepared,ephemeral_route,
                                             record_submission=record_submission)
                except TelyxError as exc:
                    # A native 4xx on a single effect is definitive. A
                    # rejection of post-effect readback is not.
                    if exc.details["kind"]=="provider_rejected":
                        from .lifecycle import ConfigurationRejected
                        raise ConfigurationRejected(**exc.details) from None
                    raise
                if expected_thread is not None and result.get("thread_peer_id") not in (None,expected_thread):
                    raise TelyxError("bot_actor_direct_topic_user_mismatch")
                if getattr(req,"direct_messages_topic_id",None) is not None:
                    if not ("direct_messages_topic_id" in result or "messages" in result):
                        result["requested_direct_messages_topic_id"]=req.direct_messages_topic_id
                        result["direct_topic_verified"]=False
                    elif "messages" in result:
                        result["direct_messages_topic_id"]=req.direct_messages_topic_id
                        result["direct_topic_verified"]=all(row.get("direct_messages_topic_id")==req.direct_messages_topic_id
                            for row in result["messages"])
                    else:
                        result["direct_topic_verified"]=result["direct_messages_topic_id"]==req.direct_messages_topic_id
                if result.get("thread_peer_id") is not None:
                    affected.add(result["thread_peer_id"])
                if method=="bot_actor_ephemeral_send":
                    affected.update(related_message_peers(result))
                self.authorize(req,method,*affected)
                return self.project({**actor,**result,"affected_peer_ids":sorted(affected)},token)
        return invoke,intent

    @staticmethod
    def send_arguments(req,business,keyboard):
        params={"chat_id":getattr(req,"destination_bot_username",None) or req.chat_id}
        if keyboard is not None:
            params["reply_markup"]=keyboard
        if business is not None:
            params["business_connection_id"]=req.business_connection_id
        if getattr(req,"topic_id",None) is not None:
            params["message_thread_id"]=req.topic_id
        if getattr(req,"direct_messages_topic_id",None) is not None:
            params["direct_messages_topic_id"]=req.direct_messages_topic_id
        if getattr(req,"reply_to",None) is not None:
            reply={"message_id":req.reply_to,"allow_sending_without_reply":False}
            quote=getattr(req,"reply_quote",None)
            if quote is not None:
                reply["quote"]=quote.text
                if quote.position is not None:
                    reply["quote_position"]=quote.position
                if quote.entities is not None:
                    reply["quote_entities"]=text_entities(quote.entities)
            params["reply_parameters"]=reply
        for field,native in (("silent","disable_notification"),("protect_content","protect_content"),
                             ("message_effect_id","message_effect_id")):
            value=getattr(req,field,None)
            if value is not None:
                params[native]=str(value) if field=="message_effect_id" else value
        preview=getattr(req,"link_preview_options",None)
        if preview is not None:
            params["link_preview_options"]=preview.model_dump(exclude_none=True)
        return params

    async def effect(self,method,req,api,actor,business,entities,keyboard,record_media_ack,content,prepared,ephemeral_route,
                     *,record_submission):
        basis="native_bot_api_acknowledgement"

        async def submit_interactive(native,**params):
            # Persist the boundary only after local files have been opened
            # and verified, immediately before the single native request.
            return await content.call(api,native,
                before_submit=lambda: record_submission(INTERACTIVE_SUBMISSION_STAGE),**params)
        if method in MEMBERSHIP_MUTATIONS:
            return await execute_membership(self,method,req,api,actor,prepared)
        if method=="bot_actor_transfer":
            params=self.send_arguments(req,None,None)
            params["from_chat_id"]=req.source_chat_id
            single=len(req.message_ids)==1
            native=("forwardMessage" if req.mode=="forward" else "copyMessage")+("" if single else "s")
            if single:
                params["message_id"]=req.message_ids[0]
            else:
                params["message_ids"]=req.message_ids
            value=await api.call(native,**params)
            if single and req.mode=="forward":
                row=verify_route(value,req,actor["bot_id"],None)
                return {**row,"source_chat_id":req.source_chat_id,"source_message_ids":req.message_ids,
                        "mode":req.mode,"delivered_count":1,"complete":True,
                        "origin_observed":"forward_origin" in row,"basis":"native_bot_api_message_acknowledgement"}
            values=[value] if single else value
            if not isinstance(values,list) or len(values)>len(req.message_ids):
                raise TelyxError("bot_actor_transfer_unconfirmed")
            ids=[]
            for row in values:
                if not isinstance(row,dict):
                    raise TelyxError("bot_actor_transfer_unconfirmed")
                ids.append(require_id(row.get("message_id"),"bot_actor_transfer_unconfirmed"))
            if len(set(ids))!=len(ids):
                raise TelyxError("bot_actor_transfer_unconfirmed")
            return {"chat_id":req.chat_id,"source_chat_id":req.source_chat_id,
                    "source_message_ids":req.message_ids,"message_ids":ids,"mode":req.mode,
                    "delivered_count":len(ids),"complete":len(ids)==len(req.message_ids),
                    "source_mapping_verified":single and bool(ids),"origin_observed":False,
                    "basis":"native_bot_api_message_id_acknowledgement"}
        if method in ("bot_actor_caption_set","bot_actor_keyboard_set"):
            params={**self.send_arguments(req,business,keyboard),"message_id":req.message_id}
            if method=="bot_actor_caption_set":
                params["caption"]=req.caption
                if entities is not None:
                    params["caption_entities"]=entities
            value=await api.call("editMessageCaption" if method=="bot_actor_caption_set" else "editMessageReplyMarkup",**params)
            row=verify_route(value,req,actor["bot_id"],business)
            if method=="bot_actor_caption_set" and row.get("caption","")!=req.caption:
                raise TelyxError("bot_actor_caption_unconfirmed")
            verify_format(row,entities,keyboard,field="caption_entities")
            return {**row,"basis":"native_bot_api_message_acknowledgement"}
        if method=="bot_actor_poll_send":
            params=self.send_arguments(req,business,keyboard)
            params.update(question=req.question.text,options=[{"text":item.text,
                **({"text_entities":text_entities(item.entities)} if item.entities is not None else {})}
                for item in req.answers],is_anonymous=req.anonymous,
                allows_multiple_answers=req.multiple_choice,type="quiz" if req.quiz else "regular")
            if req.question.entities is not None:
                params["question_entities"]=text_entities(req.question.entities)
            if req.correct_answers is not None:
                params["correct_option_ids"]=req.correct_answers
            if req.explanation is not None:
                params["explanation"]=req.explanation.text
                if req.explanation.entities is not None:
                    params["explanation_entities"]=text_entities(req.explanation.entities)
            for key in ("open_period","close_date"):
                if getattr(req,key) is not None:
                    params[key]=getattr(req,key)
            value=await api.call("sendPoll",**params)
            row=verify_route(value,req,actor["bot_id"],business)
            poll=row.get("poll")
            if (poll is None or poll["question"]!=req.question.text
                    or [item["text"] for item in poll["options"]]!=[item.text for item in req.answers]
                    or poll["type"]!=params["type"] or poll["is_anonymous"]!=req.anonymous
                    or poll["allows_multiple_answers"]!=req.multiple_choice):
                raise TelyxError("bot_actor_poll_unconfirmed")
            if req.correct_answers is not None:
                correct=poll.get("correct_option_ids")
                if correct is None and type(poll.get("correct_option_id")) is int:
                    correct=[poll["correct_option_id"]]
                if correct!=req.correct_answers:
                    raise TelyxError("bot_actor_poll_quiz_unconfirmed")
            verify_format({"entities":poll.get("question_entities",[])},text_entities(req.question.entities),None)
            for actual,expected in zip(poll["options"],req.answers):
                verify_format({"entities":actual.get("text_entities",[])},text_entities(expected.entities),None)
            for key in ("open_period","close_date"):
                if getattr(req,key) is not None and poll.get(key)!=getattr(req,key):
                    raise TelyxError("bot_actor_poll_schedule_unconfirmed")
            if req.explanation is not None and poll.get("explanation")!=req.explanation.text:
                raise TelyxError("bot_actor_poll_explanation_unconfirmed")
            if req.explanation is not None:
                verify_format({"entities":poll.get("explanation_entities",[])},
                    text_entities(req.explanation.entities),None)
            verify_format(row,None,keyboard)
            return {**row,"basis":"native_bot_api_message_acknowledgement"}
        if method=="bot_actor_poll_stop":
            params={**self.send_arguments(req,business,keyboard),"message_id":req.message_id}
            poll=poll_projection(await api.call("stopPoll",**params))
            if not poll["is_closed"] or (req.poll_id is not None and poll["poll_id"]!=req.poll_id):
                raise TelyxError("bot_actor_poll_close_unconfirmed")
            return {"chat_id":req.chat_id,"message_id":req.message_id,"poll":poll,
                    **({"business_connection_id":req.business_connection_id} if business is not None else {}),
                    "basis":"native_bot_api_poll_acknowledgement"}
        if method=="bot_actor_inline_answer":
            items=req.articles if req.articles is not None else req.results
            params={"inline_query_id":req.query_id,"results":prepared["inline_results"]}
            for key in ("cache_time","is_personal","next_offset"):
                if getattr(req,key) is not None:
                    params[key]=getattr(req,key)
            if await submit_interactive("answerInlineQuery",**params) is not True:
                raise TelyxError("bot_actor_inline_answer_unconfirmed")
            return {"sender_id":req.sender_id,"query_id":req.query_id,"result_ids":[item.id for item in items],
                    "answered":True,"basis":basis}
        if method=="bot_actor_guest_answer":
            value=await submit_interactive("answerGuestQuery",guest_query_id=req.guest_query_id,result=prepared["guest_result"])
            if not isinstance(value,dict) or not isinstance(value.get("inline_message_id"),str) or not value["inline_message_id"]:
                raise TelyxError("bot_actor_guest_answer_unconfirmed")
            return {"chat_id":req.chat_id,"guest_query_id":req.guest_query_id,
                    "inline_message_id":value["inline_message_id"],"result_id":req.result.id,
                    "answered":True,"basis":basis}
        if method in ("bot_actor_inline_edit","bot_actor_ephemeral_edit"):
            inline=method=="bot_actor_inline_edit"
            prefix="editMessage" if inline else "editEphemeralMessage"
            params={"inline_message_id":req.inline_message_id} if inline else {
                "chat_id":req.chat_id,"receiver_user_id":req.receiver_user_id,
                "ephemeral_message_id":req.ephemeral_message_id}
            result=dict(params)
            if inline and req.sender_id is not None:
                result["sender_id"]=req.sender_id
            if keyboard is not None:
                params["reply_markup"]=keyboard
            if req.text is not None or req.rich_message is not None:
                native=prefix+"Text"
                if req.rich_message is not None:
                    params["rich_message"]=prepared["rich_message"]
                else:
                    params["text"]=req.text
                    if entities is not None:
                        params["entities"]=entities
            elif req.caption is not None:
                native=prefix+"Caption"
                params["caption"]=req.caption
                if entities is not None:
                    params["caption_entities"]=entities
            elif req.media is not None:
                native=prefix+"Media"
                params["media"]=prepared["media"]
            else:
                native=prefix+"ReplyMarkup"
            if await submit_interactive(native,**params) is not True:
                raise TelyxError("bot_actor_inline_edit_unconfirmed" if inline else "bot_actor_ephemeral_edit_unconfirmed")
            return {**result,"edited":True,"content_verified":False,"basis":basis}
        if method=="bot_actor_ephemeral_send":
            params=self.send_arguments(req,None,keyboard)
            if req.receiver_user_id is None:
                params.pop("chat_id",None)
            elif req.chat_id is None:
                if ephemeral_route["chat_id"] is None:
                    raise TelyxError("bot_actor_ephemeral_chat_required",effect_dispatched=False)
                params["chat_id"]=ephemeral_route["chat_id"]
            native_route={k:getattr(req,k) for k in ("receiver_user_id","callback_query_id",
                         "replace_callback_query_message") if getattr(req,k) is not None}
            params["ephemeral_message_parameters"]=native_route
            if req.reply_to_ephemeral_id is not None:
                params["reply_parameters"]={"ephemeral_message_id":req.reply_to_ephemeral_id}
            if req.rich_message is not None:
                native="sendRichMessage"
                params["rich_message"]=prepared["rich_message"]
            else:
                native="sendMessage"
                params["text"]=req.text
                if entities is not None:
                    params["entities"]=entities
            row=message_projection(await submit_interactive(native,**params))
            if ("ephemeral_message_id" not in row or row.get("receiver_user_id")!=ephemeral_route["receiver_user_id"]
                    or ephemeral_route["chat_id"] is not None and row["chat_id"]!=ephemeral_route["chat_id"]
                    or row.get("sender_id")!=actor["bot_id"]
                    or req.topic_id is not None and row.get("topic_id")!=req.topic_id):
                raise TelyxError("bot_actor_ephemeral_scope_mismatch")
            record_media_ack([row])
            if req.text is not None and row.get("text")!=req.text or req.rich_message is not None and "rich_content" not in row:
                raise TelyxError("bot_actor_ephemeral_content_unconfirmed")
            if req.reply_to_ephemeral_id is not None and (
                    row.get("reply_ephemeral_message_id")!=req.reply_to_ephemeral_id):
                raise TelyxError("bot_actor_ephemeral_reply_unconfirmed")
            verify_format(row,entities,keyboard)
            return {**row,"delivery_verified":False,"basis":"native_bot_api_ephemeral_acknowledgement"}
        if method in ("bot_actor_ephemeral_delete","bot_actor_ephemeral_callback"):
            result={"chat_id":req.chat_id,"receiver_user_id":req.receiver_user_id,
                    "ephemeral_message_id":req.ephemeral_message_id}
            if method=="bot_actor_ephemeral_delete":
                native="deleteEphemeralMessage"
                params=dict(result)
                result["deleted"]=True
            else:
                native="answerCallbackQuery"
                params={"callback_query_id":req.callback_query_id,"show_alert":req.show_alert}
                if req.text is not None:
                    params["text"]=req.text
                result["callback_answered"]=True
            if await submit_interactive(native,**params) is not True:
                raise TelyxError("bot_actor_ephemeral_effect_unconfirmed")
            return {**result,"delivery_verified":False,"basis":basis}
        if method in ("bot_actor_live_photo_send","bot_actor_live_photo_edit"):
            params=self.send_arguments(req,business,keyboard)
            fields={"caption":req.caption}
            if entities is not None:
                fields["caption_entities"]=entities
            if method=="bot_actor_live_photo_send":
                native="sendLivePhoto"
                params.update(photo=prepared["photo"],live_photo=prepared["video"],**fields)
                if req.silent is not None:
                    params["disable_notification"]=req.silent
                if req.protect_content is not None:
                    params["protect_content"]=req.protect_content
            else:
                native="editMessageMedia"
                params.pop("message_thread_id",None)
                params.update(message_id=req.message_id,
                    media={"type":"live_photo","media":prepared["video"],"photo":prepared["photo"],**fields})
            row=verify_route(await submit_interactive(native,**params),req,actor["bot_id"],business)
            record_media_ack([row])
            if ("live_photo" not in row.get("media",{}) or "live_photo_static" not in row
                    or row.get("caption","")!=req.caption):
                raise TelyxError("bot_actor_live_photo_unconfirmed")
            verify_format(row,entities,keyboard,field="caption_entities")
            return {**row,"delivery_bytes_verified":False,"basis":"native_bot_api_message_acknowledgement"}
        if method in ("bot_actor_rich_send","bot_actor_rich_edit"):
            params=self.send_arguments(req,business,keyboard)
            if method=="bot_actor_rich_edit":
                # editMessageText does not accept the send-only topic selector.
                params.pop("message_thread_id",None)
                params["message_id"]=req.message_id
            params["rich_message"]=prepared["rich_message"]
            value=await submit_interactive("sendRichMessage" if method=="bot_actor_rich_send" else "editMessageText",**params)
            row=verify_route(value,req,actor["bot_id"],business)
            record_media_ack([row])
            if "rich_content" not in row:
                raise TelyxError("bot_actor_rich_content_unconfirmed")
            verify_format(row,None,keyboard)
            return {**row,"requested_content_sha256":digest(params["rich_message"]),
                    "content_verified":False,"basis":"native_bot_api_message_acknowledgement"}
        if method=="bot_actor_draft_send":
            params=self.send_arguments(req,None,None)
            params["draft_id"]=req.draft_id
            if req.rich_message is not None:
                params["rich_message"]=prepared["rich_message"]
            else:
                params["text"]=req.text or ""
                if entities is not None:
                    params["entities"]=entities
            for key in ("can_stop","keep_on_stop"):
                if getattr(req,key) is not None:
                    params[key]=getattr(req,key)
            if await submit_interactive("sendRichMessageDraft" if req.rich_message is not None else "sendMessageDraft",**params) is not True:
                raise TelyxError("bot_actor_draft_unconfirmed")
            return {"chat_id":req.chat_id,"topic_id":req.topic_id,"draft_id":req.draft_id,
                    "ephemeral":True,"persisted_message":False,"basis":basis}
        if method in ("bot_actor_widget_send","bot_actor_shared_widget_send"):
            params=self.send_arguments(req,None,keyboard)
            for key in ("chat_data","caption","show_caption_above_media","protect_content"):
                if getattr(req,key) is not None:
                    params[key]=getattr(req,key)
            if entities is not None:
                params["caption_entities"]=entities
            if req.silent is not None:
                params["disable_notification"]=req.silent
            if method=="bot_actor_widget_send":
                native="sendWidget"
                for key in ("html","width","height","public_data","allow_queries","is_shared"):
                    if getattr(req,key) is not None:
                        params[key]=getattr(req,key)
            else:
                native="sendSharedWidget"
                params["widget_id"]=req.widget_id
            value=await submit_interactive(native,**params)
            row=verify_route(value,req,actor["bot_id"],None)
            record_media_ack([row])
            widget=row.get("widget")
            if widget is None:
                raise TelyxError("bot_actor_widget_unconfirmed")
            if method=="bot_actor_shared_widget_send" and widget.get("id")!=req.widget_id:
                raise TelyxError("bot_actor_widget_identity_mismatch")
            if method=="bot_actor_widget_send" and req.is_shared and not widget.get("id"):
                raise TelyxError("bot_actor_widget_identity_unconfirmed")
            if req.caption is not None and row.get("caption","")!=req.caption:
                raise TelyxError("bot_actor_caption_unconfirmed")
            verify_format(row,entities,keyboard,field="caption_entities")
            checks={key:widget.get(key+"_sha256")==digest(params[key]) for key in ("html","public_data","chat_data")
                    if key in params}
            return {**row,"widget_fields_matched":checks,"content_verified":False,
                    "basis":"native_bot_api_message_acknowledgement"}
        if method=="bot_actor_widget_answer":
            params={"widget_query_id":req.widget_query_id}
            if req.data is not None:
                params["data"]=req.data
            if await submit_interactive("answerWidgetQuery",**params) is not True:
                raise TelyxError("bot_actor_widget_answer_unconfirmed")
            return {"sender_id":req.sender_id,"widget_query_id":req.widget_query_id,"answered":True,
                    **private_refs(params,("data",)),"basis":basis}
        if method in ("bot_actor_widget_edit","bot_actor_shared_widget_edit","bot_actor_inline_widget_edit"):
            if method in ("bot_actor_widget_edit","bot_actor_inline_widget_edit"):
                native="editMessageWidgetData"
                params=({"chat_id":req.chat_id,"message_id":req.message_id} if method=="bot_actor_widget_edit"
                        else {"inline_message_id":req.inline_message_id})
                for key in ("public_data","chat_data"):
                    if getattr(req,key) is not None:
                        params[key]=getattr(req,key)
            else:
                native="editSharedWidgetData"
                params={"widget_id":req.widget_id,"public_data":req.public_data}
                if req.cache_time is not None:
                    params["cache_time"]=req.cache_time
            if await submit_interactive(native,**params) is not True:
                raise TelyxError("bot_actor_widget_edit_unconfirmed")
            return {**{key:params[key] for key in ("chat_id","message_id","inline_message_id","widget_id","cache_time") if key in params},
                    **private_refs(params,("public_data","chat_data")),"edited":True,
                    "content_verified":False,"basis":basis}
        if method=="bot_actor_topic_action":
            native={"close":"closeForumTopic","reopen":"reopenForumTopic","delete":"deleteForumTopic",
                    "unpin_all":"unpinAllForumTopicMessages"}[req.action]
            if await submit_interactive(native,chat_id=req.chat_id,message_thread_id=req.topic_id) is not True:
                raise TelyxError("bot_actor_topic_unconfirmed")
            return {"chat_id":req.chat_id,"topic_id":req.topic_id,"action":req.action,"basis":basis}
        if method in ("bot_actor_topic_create","bot_actor_topic_edit"):
            params={"chat_id":req.chat_id}
            for key in ("name","icon_color","icon_custom_emoji_id"):
                if getattr(req,key,None) is not None:
                    params[key]=getattr(req,key)
            if method=="bot_actor_topic_create":
                value=await submit_interactive("createForumTopic",**params)
                if not isinstance(value,dict) or value.get("name")!=req.name:
                    raise TelyxError("bot_actor_topic_unconfirmed")
                topic=require_id(value.get("message_thread_id"),"bot_actor_topic_unconfirmed")
                return {"chat_id":req.chat_id,"topic_id":topic,"name":value["name"],
                        **native_fields(value,{"icon_color":int,"icon_custom_emoji_id":str,
                                               "is_name_implicit":bool}),"basis":basis}
            params["message_thread_id"]=req.topic_id
            if await submit_interactive("editForumTopic",**params) is not True:
                raise TelyxError("bot_actor_topic_unconfirmed")
            return {"chat_id":req.chat_id,"topic_id":req.topic_id,"edited":True,"basis":basis}
        if method=="bot_actor_inline_callback":
            params={"callback_query_id":req.callback_query_id,"show_alert":req.show_alert}
            if req.text is not None:
                params["text"]=req.text
            if await submit_interactive("answerCallbackQuery",**params) is not True:
                raise TelyxError("bot_actor_callback_unconfirmed")
            return {"sender_id":req.sender_id,"inline_message_id":req.inline_message_id,
                    "callback_answered":True,"basis":basis}
        if method in ("bot_actor_pin_set","bot_actor_reaction_set","bot_actor_chat_action",
                      "bot_actor_business_message_read","bot_actor_business_message_delete"):
            params=self.send_arguments(req,business,None)
            result={"chat_id":req.chat_id,"basis":basis}
            if business is not None:
                result["business_connection_id"]=req.business_connection_id
            if hasattr(req,"message_id"):
                params["message_id"]=req.message_id
                result["message_id"]=req.message_id
            if method=="bot_actor_pin_set":
                native="pinChatMessage" if req.pinned else "unpinChatMessage"
                if req.pinned and req.silent is not None:
                    params["disable_notification"]=req.silent
                result["pinned"]=req.pinned
            elif method=="bot_actor_reaction_set":
                native="setMessageReaction"
                params["reaction"]=[{"type":"emoji","emoji":item.emoji} if item.kind=="emoji" else
                                    {"type":"custom_emoji","custom_emoji_id":str(item.document_id)} for item in req.reactions]
                params["is_big"]=req.big
                result["reactions"]=params["reaction"]
            elif method=="bot_actor_chat_action":
                native="sendChatAction"
                params["action"]=req.action
                result["action"]=req.action
                if req.topic_id is not None:
                    result["topic_id"]=req.topic_id
            elif method=="bot_actor_business_message_read":
                native="readBusinessMessage"
                result["read"]=True
            else:
                native="deleteBusinessMessages"
                # This native method has no chat selector; the exact
                # connection/chat/message relation was proven before effect.
                params={"business_connection_id":req.business_connection_id,"message_ids":[req.message_id]}
                result["deleted"]=True
            if await api.call(native,**params) is not True:
                raise TelyxError("bot_actor_effect_unconfirmed")
            return result
        if method=="bot_actor_send_payload":
            params=self.send_arguments(req,business,keyboard)
            native,data=bot_payload_arguments(req.payload)
            value=await api.call(native,**params,**data)
            row=verify_route(value,req,actor["bot_id"],business)
            record_media_ack([row])
            return {**verify_payload(value,req,actor["bot_id"],business,keyboard),
                    "basis":"native_bot_api_message_acknowledgement"}
        if method in ("bot_actor_live_location_edit","bot_actor_live_location_stop"):
            params=self.send_arguments(req,business,keyboard)
            params["message_id"]=req.message_id
            if method.endswith("_edit"):
                native="editMessageLiveLocation"
                params.update(bot_live_fields(req))
            else:
                native="stopMessageLiveLocation"
            value=await api.call(native,**params)
            row=verify_route(value,req,actor["bot_id"],business)
            record_media_ack([row])
            actual=bot_observed_payload(value)
            if method.endswith("_edit"):
                from .native_payload import LiveLocationFields
                expected={"kind":"live_location",**{k:getattr(req,k) for k in LiveLocationFields.model_fields}}
                row.update(compare_payload(actual,expected))
            elif actual is None or actual["kind"]!="location":
                raise TelyxError("bot_actor_live_location_stop_unconfirmed")
            else:
                row["live_location_stopped"]=True
            return {**verify_format(row,None,keyboard),"basis":"native_bot_api_message_acknowledgement"}
        if method=="bot_actor_send_album":
            params=self.send_arguments(req,business,None)
            params["media"]=[input_media(item,item.media_kind,f"file{i}",entity)
                             for i,(item,entity) in enumerate(zip(req.files,entities))]
            async with AsyncExitStack() as stack:
                uploads=[]
                for i,item in enumerate(req.files):
                    stream=await stack.enter_async_context(item.open_content())
                    uploads.append((f"file{i}",item.filename,stream,item.content_ref.size))
                values=await api.call_files("sendMediaGroup",uploads,**params)
            if not isinstance(values,list):
                raise TelyxError("bot_actor_album_unconfirmed")
            rows=[]
            for value in values:
                # Only journal exact verified route identities. An incomplete
                # array is not proof of the full native group or source order.
                row=verify_route(value,req,actor["bot_id"],business)
                if any(r["message_id"]==row["message_id"] for r in rows):
                    raise TelyxError("bot_actor_album_identity_unconfirmed")
                rows.append(row)
                record_media_ack(rows)
            if len(rows)!=len(req.files):
                raise TelyxError("bot_actor_album_count_unconfirmed")
            group=rows[0].get("media_group_id")
            if not group or any(row.get("media_group_id")!=group for row in rows):
                raise TelyxError("bot_actor_album_group_unconfirmed")
            if [row["message_id"] for row in rows]!=sorted(row["message_id"] for row in rows):
                raise TelyxError("bot_actor_album_order_unconfirmed")
            messages=[verify_media(row,item,item.media_kind,entity)
                      for row,item,entity in zip(rows,req.files,entities)]
            return {"chat_id":req.chat_id,"media_group_id":group,"messages":messages,
                    "message_ids":[row["message_id"] for row in rows],"complete":True,
                    "delivery_bytes_verified":False,
                    "basis":"native_bot_api_message_group_acknowledgement"}
        if method in ("bot_actor_send_media","bot_actor_edit_media"):
            methods={"document":"sendDocument","photo":"sendPhoto","audio":"sendAudio",
                     "video":"sendVideo","animation":"sendAnimation","voice":"sendVoice",
                     "video_note":"sendVideoNote","sticker":"sendSticker"}
            params=self.send_arguments(req,business,keyboard)
            if method=="bot_actor_edit_media":
                field="file0"
                native="editMessageMedia"
                params.update(message_id=req.message_id,
                              media=input_media(req.media,req.media_kind,field,entities))
            else:
                native=methods[req.media_kind]
                field=req.media_kind
                if req.media_kind not in ("video_note","sticker"):
                    params["caption"]=req.media.caption
                    if entities is not None:
                        params["caption_entities"]=entities
            async with req.media.open_content() as stream:
                value=await api.call_file(native,field,req.media.filename,
                    stream,req.media.content_ref.size,**params)
            row=verify_route(value,req,actor["bot_id"],business)
            record_media_ack([row])
            return {**verify_media(row,req.media,req.media_kind,entities,keyboard),
                    "basis":"native_bot_api_message_acknowledgement"}
        if method=="bot_actor_paid_media_send":
            params={**self.send_arguments(req,business,keyboard),"star_count":req.star_count,
                    "media":prepared["paid_media"],"caption":req.caption}
            if req.payload is not None:
                params["payload"]=req.payload
            if req.show_caption_above_media is not None:
                params["show_caption_above_media"]=req.show_caption_above_media
            if entities is not None:
                params["caption_entities"]=entities
            value=await content.call(api,"sendPaidMedia",
                before_submit=lambda:record_submission(COMMERCE_SUBMISSION_STAGE),**params)
            row=verify_route(value,req,actor["bot_id"],business)
            record_media_ack([row])
            paid=row.get("paid_media",{})
            expected=[item.type for item in req.media]
            actual=[item["type"] for item in paid.get("items",[])]
            if (paid.get("star_count")!=req.star_count or len(actual)!=len(expected) or
                    any(a not in (e,"preview") for a,e in zip(actual,expected)) or row.get("caption","")!=req.caption):
                raise TelyxError("bot_actor_paid_media_unconfirmed")
            verify_format(row,entities,keyboard,field="caption_entities")
            if req.show_caption_above_media is not None:
                row.setdefault("delivery_verification",{})["show_caption_above_media"]=(
                    "not_observed" if "show_caption_above_media" not in row else
                    "matched" if row["show_caption_above_media"]==req.show_caption_above_media else "provider_fields_differ")
            return {**row,"paid_media_payload_sha256":digest(req.payload) if req.payload is not None else None,
                    "media_types_verified":actual==expected,"payload_readback_verified":False,
                    "purchase_verified":False,"settlement_verified":False,
                    "basis":"native_bot_api_paid_media_acknowledgement"}
        if method=="bot_actor_stars_invoice_send":
            params={**self.send_arguments(req,None,None),"title":req.title,
                    "description":req.description,"payload":req.invoice_payload,"currency":"XTR",
                    "prices":[{"label":req.price_label,"amount":req.amount}],"provider_token":""}
            for key in ("start_parameter","photo_url","photo_size","photo_width","photo_height"):
                if getattr(req,key) is not None:
                    params[key]=getattr(req,key)
            record_submission(COMMERCE_SUBMISSION_STAGE)
            value=await api.call("sendInvoice",**params)
            row=verify_route(value,req,actor["bot_id"],None)
            record_media_ack([row])
            invoice=row.get("invoice",{})
            if any(invoice.get(k)!=v for k,v in (("title",req.title),("description",req.description),
                                                  ("currency","XTR"),("total_amount",req.amount))):
                raise TelyxError("bot_actor_invoice_unconfirmed")
            if req.start_parameter is not None and invoice.get("start_parameter_sha256")!=digest(req.start_parameter):
                raise TelyxError("bot_actor_invoice_start_parameter_unconfirmed")
            return {**row,"invoice_payload_sha256":digest(req.invoice_payload),
                    "payload_readback_verified":False,"payment_verified":False,
                    "basis":"native_bot_api_invoice_acknowledgement"}
        if method=="bot_actor_pre_checkout_answer":
            params={"pre_checkout_query_id":prepared["pre_checkout_query_id"],"ok":req.ok}
            if req.error_message is not None:
                params["error_message"]=req.error_message
            record_submission(COMMERCE_SUBMISSION_STAGE)
            value=await api.call("answerPreCheckoutQuery",**params)
            if value is not True:
                raise TelyxError("bot_actor_pre_checkout_answer_unconfirmed")
            return {"update_key":req.update_key,"sender_id":req.sender_id,"currency":req.currency,
                    "total_amount":req.total_amount,"invoice_payload_sha256":req.invoice_payload_sha256,
                    "checkout_approved":req.ok,"answered":True,"payment_verified":False,"basis":basis}
        if method=="bot_actor_send_reply_markup":
            params={**self.send_arguments(req,None,keyboard),"text":req.text}
            if entities is not None:
                params["entities"]=entities
            value=await api.call("sendMessage",**params)
            row=verify_route(value,req,actor["bot_id"],None)
            record_media_ack([row])
            row=verify_message(value,req,actor["bot_id"],None,entities,None)
            return {**row,"reply_markup_kind":req.reply_markup.kind,
                    "reply_markup_sha256":digest(keyboard),"reply_markup_verified":False,
                    "basis":"native_bot_api_message_acknowledgement"}
        if method in ("bot_actor_send","bot_actor_edit"):
            params={**self.send_arguments(req,business,keyboard),"text":req.text}
            if entities is not None:
                params["entities"]=entities
            if method=="bot_actor_edit":
                params["message_id"]=req.message_id
            value=await api.call("sendMessage" if method=="bot_actor_send" else "editMessageText",**params)
            row=verify_route(value,req,actor["bot_id"],business)
            record_media_ack([row])
            result={**verify_message(value,req,actor["bot_id"],business,entities,keyboard),
                    "basis":"native_bot_api_message_acknowledgement"}
            if getattr(req,"destination_bot_username",None) is not None:
                if result["chat_type"]!="private":
                    raise TelyxError("bot_actor_destination_identity_mismatch")
                result.update(destination_bot_username=req.destination_bot_username,
                              destination_bot_id=req.chat_id,recipient_delivery_verified=False)
            return result
        if method=="bot_actor_delete":
            value=await api.call("deleteMessage",chat_id=req.chat_id,message_id=req.message_id)
            if value is not True:
                raise TelyxError("bot_actor_delete_unconfirmed")
            return {"chat_id":req.chat_id,"message_id":req.message_id,"deleted":True,
                    "basis":"native_bot_api_acknowledgement"}
        if method=="bot_actor_answer_callback":
            params={"callback_query_id":req.callback_query_id,"show_alert":req.show_alert}
            if req.text is not None:
                params["text"]=req.text
            value=await api.call("answerCallbackQuery",**params)
            if value is not True:
                raise TelyxError("bot_actor_callback_unconfirmed")
            return {"chat_id":req.chat_id,"message_id":req.message_id,"callback_answered":True,
                    "basis":"native_bot_api_acknowledgement"}
        if method=="managed_bot_access_set":
            value=await api.call("setManagedBotAccessSettings",user_id=req.managed_bot_id,
                is_access_restricted=req.is_access_restricted,added_user_ids=req.added_user_ids)
            if value is not True:
                raise TelyxError("managed_bot_access_unconfirmed")
            try:
                actual=access_projection(await api.call("getManagedBotAccessSettings",user_id=req.managed_bot_id))
                if actual!={"is_access_restricted":req.is_access_restricted,"added_user_ids":sorted(req.added_user_ids)}:
                    raise TelyxError("managed_bot_access_readback_mismatch")
            except Exception as exc:
                raise TelyxError("managed_bot_access_readback_unconfirmed",error_type=type(exc).__name__) from None
            return {"managed_bot_id":req.managed_bot_id,**actual,"basis":"native_bot_api_readback"}
        raise TelyxError("unknown_bot_actor_method")
