# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Explicit Bot API actor operations, never a user-session impersonation."""
from .bot_api import redact_json
from .config import TelyxError
from .message_content import redact_projected_links
from .store import digest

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
    keyboard=getattr(req,"inline_keyboard",None)
    return None if keyboard is None else {"inline_keyboard":[
        [button.model_dump(exclude_none=True) for button in row] for row in keyboard]}


def message_projection(value):
    if not isinstance(value,dict):
        raise TelyxError("bot_actor_message_unconfirmed")
    mid=value.get("message_id")
    if type(mid) is not int or mid<0:
        raise TelyxError("bot_actor_message_unconfirmed")
    row={"message_id":mid,**chat_projection(value.get("chat"))}
    if mid==0:
        row["ordinary_message_available"]=False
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
    if value.get("sender_chat") is not None:
        row["sender_chat_id"]=chat_projection(value["sender_chat"])["chat_id"]
    if value.get("reply_to_message") is not None:
        reply=value["reply_to_message"]
        if not isinstance(reply,dict):
            raise TelyxError("bot_actor_reply_unconfirmed")
        row["reply_to"]=require_id(reply.get("message_id"))
        if reply.get("chat") is not None:
            row["reply_chat_id"]=chat_projection(reply["chat"])["chat_id"]
    if isinstance(value.get("entities"),list):
        row["entities"]=[{k:v for k,v in e.items() if k in
            ("type","offset","length","language","url","custom_emoji_id")} for e in value["entities"] if isinstance(e,dict)]
    if isinstance(value.get("reply_markup"),dict):
        keyboard=value["reply_markup"].get("inline_keyboard")
        if isinstance(keyboard,list):
            row["inline_keyboard"]=[[{k:b[k] for k in ("text","callback_data","url") if k in b}
                for b in buttons if isinstance(b,dict)] for buttons in keyboard if isinstance(buttons,list)]
    row["media_kinds"]=[kind for kind in ("animation","audio","document","photo","sticker","video",
                                           "video_note","voice","contact","location","poll","venue")
                        if kind in value]
    return row


def verify_message(value,req,bot_id,business,expected_entities,expected_markup):
    row=message_projection(value)
    if row["message_id"]<=0:
        raise TelyxError("bot_actor_message_not_yet_available")
    if row["chat_id"]!=req.chat_id or row.get("business_connection_id")!=getattr(req,"business_connection_id",None):
        raise TelyxError("bot_actor_message_scope_mismatch")
    if getattr(req,"message_id",None) is not None and row["message_id"]!=req.message_id:
        raise TelyxError("bot_actor_message_identity_mismatch")
    if getattr(req,"topic_id",None) is not None and row.get("topic_id")!=req.topic_id:
        raise TelyxError("bot_actor_message_topic_mismatch")
    if getattr(req,"reply_to",None) is not None and (
            row.get("reply_to")!=req.reply_to or row.get("reply_chat_id")!=req.chat_id):
        raise TelyxError("bot_actor_reply_unconfirmed")
    if row.get("text")!=req.text:
        raise TelyxError("bot_actor_message_text_unconfirmed")
    if business is not None:
        if row.get("sender_business_bot_id") not in (None,bot_id):
            raise TelyxError("bot_actor_message_sender_mismatch")
        # An edit can target a message originally sent by the Business user.
        if getattr(req,"message_id",None) is None and row.get("sender_business_bot_id")!=bot_id:
            raise TelyxError("bot_actor_business_sender_unconfirmed")
    elif row["chat_type"]!="channel" and "sender_chat_id" not in row and row.get("sender_id")!=bot_id:
        raise TelyxError("bot_actor_message_sender_mismatch")
    if expected_entities is not None:
        actual=list(row.get("entities",[]))
        for item in expected_entities:
            if item not in actual:
                raise TelyxError("bot_actor_entities_unconfirmed")
            actual.remove(item)
        manual=set(ENTITIES.values())-{"mention","hashtag","cashtag","bot_command","url","email","phone_number"}
        if any(item.get("type") in manual|{"expandable_blockquote","text_mention"} for item in actual):
            raise TelyxError("bot_actor_entities_unconfirmed")
    if expected_markup is not None and row.get("inline_keyboard",[])!=expected_markup["inline_keyboard"]:
        raise TelyxError("bot_actor_keyboard_unconfirmed")
    return row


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


def update_projection(update):
    if not isinstance(update,dict):
        raise TelyxError("bot_actor_update_unconfirmed")
    uid=require_id(update.get("update_id"),"bot_actor_update_unconfirmed")
    kinds=[key for key in update if key!="update_id"]
    if len(kinds)!=1 or not isinstance(update[kinds[0]],dict):
        raise TelyxError("bot_actor_update_unconfirmed")
    kind=kinds[0];value=update[kind]
    row={"update_id":uid,"kind":kind}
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
                  "deleted_business_messages"):
        row.update(chat_projection(value.get("chat")))
        related.add(row["chat_id"])
        if isinstance(value.get("from"),dict):
            row["sender_id"]=user_id(value["from"])
            related.add(row["sender_id"])
        if kind in ("my_chat_member","chat_member"):
            member=value.get("new_chat_member")
            if isinstance(member,dict):
                row["participant_id"]=user_id(member.get("user"))
                row["status"]=member.get("status")
                related.add(row["participant_id"])
        if kind=="deleted_business_messages":
            row["business_connection_id"]=value.get("business_connection_id")
            row["message_ids"]=[require_id(mid) for mid in value.get("message_ids",[])]
    elif isinstance(value.get("from"),dict):
        row["sender_id"]=user_id(value["from"])
        related.add(row["sender_id"])
    message=row.get("message",{})
    for key in ("sender_id","sender_chat_id","sender_business_bot_id","reply_chat_id"):
        if message.get(key) is not None:
            related.add(message[key])
    row["related_peer_ids"]=sorted(related)
    return row


class BotActor:
    def __init__(self,lifecycle):
        self.lifecycle=lifecycle
        self.core=lifecycle.core

    def authorize(self,req,method,*ids):
        self.core.guard_evidence(req)
        self.core.authority.check(req,method)
        for mid in ids:
            self.core.authority.check(req,method,marked_id=mid)

    def input_ids(self,req):
        return [mid for mid in (getattr(req,"chat_id",None),getattr(req,"user_id",None),
                                getattr(req,"managed_bot_id",None),*getattr(req,"added_user_ids",[]))
                if mid is not None]

    async def business(self,req,method,api,connection_id):
        value=business_projection(await api.call("getBusinessConnection",business_connection_id=connection_id),connection_id)
        self.authorize(req,method,value["owner_id"],value["user_chat_id"])
        return value

    async def updates(self,req,method,api):
        # A short explicit observation: no offset, no subscription changes,
        # no webhook removal, no implicit acknowledgement of other updates.
        params={}
        if getattr(req,"limit",None) is not None:
            params["limit"]=req.limit
        result=await api.call("getUpdates",**params)
        if not isinstance(result,list):
            raise TelyxError("bot_actor_updates_unconfirmed")
        seen=set();rows=[];filtered=False;connections={}
        for update in result:
            row=update_projection(update)
            if row["update_id"] in seen:
                raise TelyxError("bot_actor_updates_unconfirmed")
            seen.add(row["update_id"])
            try:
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
                "complete":False,"basis":"native_unconfirmed_update_page"}

    async def read(self,method,req,session):
        self.authorize(req,method,*self.input_ids(req))
        await session.connect()
        account_lock,bot_lock=self.lifecycle.locks(req,session)
        async with account_lock,bot_lock:
            token,api,bot=await self.lifecycle.existing(req,session)
            self.authorize(req,method,*self.input_ids(req))
            if method=="bot_actor_identity":
                value=await self.lifecycle.verified_bot_info(api,self.lifecycle.target(req),bot["bot_id"])
                result={k:v for k,v in value.items() if k in ("id","username","first_name","is_bot") or type(v) is bool}
            elif method=="bot_actor_chat_read":
                result=chat_projection(await api.call("getChat",chat_id=req.chat_id),req.chat_id)
            elif method=="bot_actor_member_read":
                value=await api.call("getChatMember",chat_id=req.chat_id,user_id=req.user_id)
                if not isinstance(value,dict) or user_id(value.get("user"))!=req.user_id or not isinstance(value.get("status"),str):
                    raise TelyxError("bot_actor_member_unconfirmed")
                result={"chat_id":req.chat_id,"user_id":req.user_id,"status":value["status"],
                        "rights":{k:v for k,v in value.items() if type(v) is bool}}
            elif method=="bot_actor_business_read":
                result=await self.business(req,method,api,req.business_connection_id)
            elif method=="bot_actor_updates_peek":
                result=await self.updates(req,method,api)
            elif method=="managed_bot_access_read":
                result=access_projection(await api.call("getManagedBotAccessSettings",user_id=req.managed_bot_id))
                self.authorize(req,method,*result["added_user_ids"])
                result["managed_bot_id"]=req.managed_bot_id
            else:
                raise TelyxError("unknown_bot_actor_method")
            related=set(self.input_ids(req))
            if method=="bot_actor_business_read":
                related.update((result["owner_id"],result["user_chat_id"]))
            elif method=="managed_bot_access_read":
                related.update(result["added_user_ids"])
            elif method=="bot_actor_updates_peek":
                for update in result["updates"]:
                    related.update(update["related_peer_ids"])
            self.authorize(req,method,*related)
            return self.project({**bot,**result,"affected_peer_ids":sorted(related)},token)

    @staticmethod
    def project(result,token):
        return redact_json(redact_projected_links(result),known_tokens=(token,))

    async def prepare(self,method,req,session):
        self.authorize(req,method,*self.input_ids(req))
        await session.connect()
        _,_,bot=await self.lifecycle.existing(req,session)
        expected=bot["bot_id"]
        expected_entities=text_entities(req.entities) if hasattr(req,"entities") else None
        expected_markup=markup(req)
        intent={"action":method,"username":bot["username"].casefold(),
                "bot_actor_id":expected,"affected_peer_ids":sorted(set(self.input_ids(req))),
                "parameters_sha256":digest(req.model_dump(mode="json",exclude={"operation_id"}))}

        async def invoke():
            account_lock,bot_lock=self.lifecycle.locks(req,session)
            async with account_lock,bot_lock:
                self.authorize(req,method,*self.input_ids(req))
                token,api,actor=await self.lifecycle.existing(req,session)
                if actor["bot_id"]!=expected:
                    raise TelyxError("bot_actor_identity_changed")
                affected=set(self.input_ids(req))
                business=None
                if getattr(req,"business_connection_id",None) is not None:
                    business=await self.business(req,method,api,req.business_connection_id)
                    affected.update((business["owner_id"],business["user_chat_id"]))
                    if not business["is_enabled"]:
                        raise TelyxError("bot_actor_business_connection_disabled")
                if method=="managed_bot_access_set":
                    before=access_projection(await api.call("getManagedBotAccessSettings",user_id=req.managed_bot_id))
                    affected.update(before["added_user_ids"])
                if method=="bot_actor_answer_callback":
                    batch=await self.updates(req,method,api)
                    matches=[row for row in batch["updates"] if row["kind"]=="callback_query"
                             and row.get("callback_query_id")==req.callback_query_id
                             and row.get("message",{}).get("chat_id")==req.chat_id
                             and row.get("message",{}).get("message_id")==req.message_id]
                    if len(matches)!=1:
                        raise TelyxError("bot_actor_callback_not_observed")
                    affected.update(matches[0]["related_peer_ids"])
                self.authorize(req,method,*affected)
                self.core.journal.progress(req.operation_id,{"stage":"bot_actor_prepared",
                    "bot_actor_id":expected,"affected_peer_ids":sorted(affected)})
                # A provider success is a native acknowledgement, not an
                # independent getMessage readback (Bot API has no such RPC).
                try:
                    result=await self.effect(method,req,api,actor,business,expected_entities,expected_markup)
                except TelyxError as exc:
                    # A native 4xx on a single effect is definitive. A
                    # rejection of post-effect readback is not.
                    if exc.details["kind"]=="provider_rejected":
                        from .lifecycle import ConfigurationRejected
                        raise ConfigurationRejected(**exc.details) from None
                    raise
                if result.get("thread_peer_id") is not None:
                    affected.add(result["thread_peer_id"])
                self.authorize(req,method,*affected)
                return self.project({**actor,**result,"affected_peer_ids":sorted(affected)},token)
        return invoke,intent

    async def effect(self,method,req,api,actor,business,entities,keyboard):
        if method in ("bot_actor_send","bot_actor_edit"):
            params={"chat_id":req.chat_id,"text":req.text}
            if entities is not None:
                params["entities"]=entities
            if keyboard is not None:
                params["reply_markup"]=keyboard
            if business is not None:
                params["business_connection_id"]=req.business_connection_id
            if method=="bot_actor_send":
                if req.topic_id is not None:
                    params["message_thread_id"]=req.topic_id
                if req.reply_to is not None:
                    params["reply_parameters"]={"message_id":req.reply_to,"allow_sending_without_reply":False}
            else:
                params["message_id"]=req.message_id
            value=await api.call("sendMessage" if method=="bot_actor_send" else "editMessageText",**params)
            return {**verify_message(value,req,actor["bot_id"],business,entities,keyboard),
                    "basis":"native_bot_api_message_acknowledgement"}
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
