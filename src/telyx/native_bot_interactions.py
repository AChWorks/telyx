# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native deep-link starts and explicitly selected request-peer responses."""
import hashlib
import secrets

from telethon import functions,types,utils

from .config import TelyxError
from .diagnostic import native_readback_error
from .native_communities import resolve_marked_entity
from .native_interactions import update_vector
from .peers import describe_peer,peer_id,sent_by_actor
from .native_participants import admin_fields


def exact_bot(bot,actor):
    identity=describe_peer(bot,actor_id=actor)
    if identity.kind!="bot" or identity.representation!="full":
        raise TelyxError("native_bot_required")
    return identity.marked_id


def request_peer_constraints(native):
    peer_type=native.peer_type
    result={}
    for key in ("bot","premium","creator","bot_participant","has_username","forum"):
        value=getattr(peer_type,key,None)
        if value is not None:
            result[key]=bool(value)
    for key in ("user_admin_rights","bot_admin_rights"):
        rights=getattr(peer_type,key,None)
        if isinstance(rights,types.ChatAdminRights):
            result[key]={name:bool(getattr(rights,name,None)) for name in admin_fields()}
    return result


def shared_peer_fields(action):
    if isinstance(action,types.MessageActionRequestedPeer):
        ids=[peer_id(p) for p in action.peers]
    elif isinstance(action,types.MessageActionRequestedPeerSentMe):
        refs=[]
        for p in action.peers:
            if isinstance(p,types.RequestedPeerUser):
                refs.append(types.PeerUser(p.user_id))
            elif isinstance(p,types.RequestedPeerChat):
                refs.append(types.PeerChat(p.chat_id))
            elif isinstance(p,types.RequestedPeerChannel):
                refs.append(types.PeerChannel(p.channel_id))
            else:
                raise TelyxError("requested_peer_identity_unconfirmed")
        ids=[peer_id(p) for p in refs]
    else:
        return None
    if not ids or len(ids)!=len(set(ids)) or type(action.button_id) is not int:
        raise TelyxError("requested_peer_identity_unconfirmed")
    return {"request_id":action.button_id,"shared_peer_ids":ids}


def same_outgoing(message,marked,actor,cls):
    return (isinstance(message,cls) and type(message.id) is int and message.id>0
            and peer_id(message.peer_id)==marked and sent_by_actor(message,actor,marked))


def response_message_id(response,match,*,random_id=None):
    updates=update_vector(response)
    mapped=[u.id for u in updates if isinstance(u,types.UpdateMessageID)
            and random_id is not None and u.random_id==random_id]
    observed=[u.message.id for u in updates if isinstance(u,(types.UpdateNewMessage,types.UpdateNewChannelMessage))
              and match(u.message)]
    if isinstance(response,types.UpdateShortSentMessage):
        mapped=[response.id]
    if (len(mapped)>1 or len(observed)>1 or
            mapped and observed and mapped!=observed):
        raise TelyxError("native_bot_message_ack_unconfirmed")
    ids=mapped or observed
    if len(ids)!=1 or type(ids[0]) is not int or ids[0]<=0:
        raise TelyxError("native_bot_message_ack_unconfirmed")
    return ids[0]


async def prepare_start(client,entity,bot,actor,req,check,authorize,progress):
    bot_id=exact_bot(bot,actor)
    destination=describe_peer(entity,actor_id=actor)
    marked=destination.marked_id
    if destination.representation!="full" or (marked!=bot_id and
            destination.kind not in ("basic_group","supergroup","gigagroup")):
        raise TelyxError("bot_start_chat_not_supported")
    source=utils.get_input_user(bot)
    target=utils.get_input_peer(entity)
    authorize(bot_id)
    username=bot.username
    context={"source_target":req.source_target or req.target,"source_marked_id":bot_id,
             "destination_marked_id":marked,
             "start_param_sha256":hashlib.sha256(req.start_param.encode()).hexdigest()}
    if marked==bot_id:
        command="/start"
    else:
        if not username:
            raise TelyxError("bot_start_username_unavailable")
        command="/start@"+username
    expected=command+" "+req.start_param

    def match(message):
        # Telegram may expose only the command in the sender's history.
        # For the exact native request, correlate the acknowledgement and
        # readback; do not conflate command identity with the bot receiving
        # the parameter. A different parameter is still a mismatch.
        return same_outgoing(message,marked,actor,types.Message) and message.message in (command,expected)

    async def invoke():
        check()
        authorize(bot_id)
        random_id=secrets.randbits(63) or 1
        response=await client(functions.messages.StartBotRequest(source,target,req.start_param,random_id=random_id))
        try:
            check()
            mid=response_message_id(response,match,random_id=random_id)
            progress({"stage":"native_bot_start_ack","message_id":mid,**context})
            message=await client.get_messages(entity,ids=mid)
            check()
            authorize(bot_id)
            if not match(message) or message.id!=mid:
                raise TelyxError("bot_start_message_unconfirmed")
            # A deep-link parameter can be a credential; keep only digest.
            echoed=message.message==expected
            return {"message_id":mid,"outgoing":True,**context,"parameter_echoed":echoed,
                    "parameter_verification":"sender_history_echo" if echoed else "provider_omitted_parameter",
                    "bot_receipt_verified":False,"basis":"native_bot_start_readback"}
        except Exception as exc:
            raise native_readback_error("bot_start_readback_unconfirmed",exc) from None
    return invoke,context


def request_matches(peer_type,entity,actor):
    peer=describe_peer(entity,actor_id=actor)
    if peer.representation!="full":
        return False
    if isinstance(peer_type,types.RequestPeerTypeUser):
        if not isinstance(entity,types.User):
            return False
        return all(value is None or bool(getattr(entity,name,None))==value
                   for name,value in (("bot",peer_type.bot),("premium",peer_type.premium)))
    if isinstance(peer_type,types.RequestPeerTypeChat):
        if peer.kind not in ("basic_group","supergroup","gigagroup"):
            return False
    elif isinstance(peer_type,types.RequestPeerTypeBroadcast):
        if peer.kind!="broadcast":
            return False
    else:
        # Creating a managed bot and sharing an existing peer are distinct
        # native contracts; never turn a selection into implicit creation.
        raise TelyxError("requested_peer_kind_unavailable",peer_kind=type(peer_type).__name__)
    if getattr(peer_type,"creator",None) and not getattr(entity,"creator",False):
        return False
    if getattr(peer_type,"forum",None) is not None and peer.forum!=peer_type.forum:
        return False
    if peer_type.has_username is not None:
        active=bool(getattr(entity,"username",None) or any(
            row.active for row in getattr(entity,"usernames",None) or []))
        if active!=peer_type.has_username:
            return False
    # Native membership and admin-right requirements are checked by
    # Telegram at dispatch; never infer a successful grant from selection.
    return True


async def prepare_share(client,bot,actor,req,check,authorize,progress,key_for):
    marked=exact_bot(bot,actor)
    authorize(marked)
    for mid in req.peer_ids:
        authorize(mid)

    async def button_now():
        message=await client.get_messages(bot,ids=req.button.message_id)
        check()
        if (not isinstance(message,types.Message) or message.id!=req.button.message_id
                or peer_id(message.peer_id)!=marked or message.out or message.sender_id!=marked
                or not isinstance(message.reply_markup,types.ReplyKeyboardMarkup)):
            raise TelyxError("requested_peer_button_message_unconfirmed")
        rows=message.reply_markup.rows
        r,c=req.button.row,req.button.column
        if r>=len(rows) or c>=len(rows[r].buttons):
            raise TelyxError("button_not_found")
        button=rows[r].buttons[c]
        if key_for(message,button)!=req.button.button_key:
            raise TelyxError("button_identity_changed")
        if not isinstance(button.type,types.ButtonTypeRequestPeer):
            raise TelyxError("requested_peer_button_required")
        if len(req.peer_ids)>button.type.max_quantity:
            raise TelyxError("requested_peer_quantity_exceeded",max_quantity=button.type.max_quantity)
        return button.type

    native=await button_now()
    selected=[]
    for mid in req.peer_ids:
        entity=await resolve_marked_entity(client,mid,actor,check)
        if not request_matches(native.peer_type,entity,actor):
            raise TelyxError("requested_peer_constraints_mismatch")
        ref=utils.get_input_peer(entity,allow_self=False)
        if peer_id(ref)!=mid:
            raise TelyxError("requested_peer_identity_unconfirmed")
        selected.append(ref)
    context={"button_message_id":req.button.message_id,"request_id":native.button_id,
             "shared_peer_ids":list(req.peer_ids),"affected_peer_ids":sorted(set(req.peer_ids))}

    def match(message):
        if not same_outgoing(message,marked,actor,types.MessageService):
            return False
        if not isinstance(message.action,types.MessageActionRequestedPeer):
            return False
        fields=shared_peer_fields(message.action)
        return (fields is not None and fields["request_id"]==native.button_id and
                set(fields["shared_peer_ids"])==set(req.peer_ids))

    async def invoke():
        check()
        authorize(marked)
        for mid in req.peer_ids:
            authorize(mid)
        fresh=await button_now()
        if bytes(fresh)!=bytes(native):
            raise TelyxError("button_identity_changed")
        authorize(marked)
        for mid in req.peer_ids:
            authorize(mid)
        response=await client(functions.messages.SendBotRequestedPeerRequest(
            utils.get_input_peer(bot),native.button_id,selected,msg_id=req.button.message_id))
        try:
            check()
            mid=response_message_id(response,match)
            progress({"stage":"native_requested_peers_ack","message_id":mid,**context})
            message=await client.get_messages(bot,ids=mid)
            check()
            authorize(marked)
            for identifier in req.peer_ids:
                authorize(identifier)
            if not match(message) or message.id!=mid:
                raise TelyxError("requested_peer_service_unconfirmed")
            return {"message_id":mid,"outgoing":True,**context,**shared_peer_fields(message.action),
                    "basis":"native_requested_peer_service_readback"}
        except Exception as exc:
            raise native_readback_error("requested_peer_readback_unconfirmed",exc) from None
    return invoke,context
