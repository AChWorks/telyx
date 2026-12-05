# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native profile appearance and ordered saved music, with exact readback."""
from telethon import functions,types,utils

from .bot_api import redact_json
from .config import TelyxError
from .diagnostic import native_readback_error
from .native_account import self_snapshot
from .native_chats import full_chat,chat_context
from .native_business import emoji_projection
from .peers import peer_id,describe_peer

PROFILE_READS={"profile_color_catalog","profile_background_emojis",
               "account_profile_appearance_read","account_profile_music_list",
               "account_profile_music_source"}
PROFILE_MUTATIONS={"account_profile_color_set","account_profile_tab_set","account_profile_music_set"}
CHAT_PROFILE_MUTATIONS={"chat_profile_color_set","chat_profile_tab_set"}
TABS={name:getattr(types,"ProfileTab"+name.title()) for name in
      ("posts","gifts","media","files","music","voice","links","gifs")}


async def uncached(client,request,not_modified,check):
    result=await client(request(0))
    check()
    if isinstance(result,not_modified):
        result=await client(request(1))
        check()
    return result


def palette(native):
    if native is None:
        return None
    if isinstance(native,types.help.PeerColorSet):
        return {"kind":"message","colors":list(native.colors)}
    if isinstance(native,types.help.PeerColorProfileSet):
        return {"kind":"profile","palette_colors":list(native.palette_colors),
                "background_colors":list(native.bg_colors),"story_colors":list(native.story_colors)}
    raise TelyxError("profile_palette_snapshot_unavailable")


async def color_catalog(client,kind,check):
    request=(functions.help.GetPeerProfileColorsRequest if kind=="profile" else functions.help.GetPeerColorsRequest)
    response=await uncached(client,request,types.help.PeerColorsNotModified,check)
    if not isinstance(response,types.help.PeerColors):
        raise TelyxError("profile_palette_catalog_unavailable")
    rows=[]
    seen=set()
    for value in response.colors:
        if (not isinstance(value,types.help.PeerColorOption) or type(value.color_id) is not int
                or value.color_id<0 or value.color_id in seen):
            raise TelyxError("profile_palette_identity_unconfirmed")
        seen.add(value.color_id)
        rows.append({"color_id":value.color_id,"hidden":bool(value.hidden),
                     "light":palette(value.colors),"dark":palette(value.dark_colors),
                     "channel_min_level":value.channel_min_level,"group_min_level":value.group_min_level})
    return {"kind":kind,"palettes":rows,"complete":True,"basis":"native_peer_colors"}


async def background_emojis(client,check):
    response=await uncached(client,functions.account.GetDefaultBackgroundEmojisRequest,types.EmojiListNotModified,check)
    if not isinstance(response,types.EmojiList):
        raise TelyxError("profile_background_emoji_catalog_unavailable")
    ids=list(response.document_id)
    if len(set(ids))!=len(ids) or any(type(i) is not int or i==0 for i in ids):
        raise TelyxError("profile_background_emoji_identity_unconfirmed")
    return {"document_ids":ids,"complete":True,"basis":"native_background_emojis"}


def color_projection(native):
    if native is None:
        return {"kind":"default"}
    if isinstance(native,types.PeerColor):
        if native.color is None and not native.background_emoji_id:
            return {"kind":"default"}
        return {"kind":"custom","color_id":native.color,
                "background_emoji_id":native.background_emoji_id or None}
    if isinstance(native,types.PeerColorCollectible):
        return {"kind":"collectible","collectible_id":native.collectible_id,
                "gift_emoji_id":native.gift_emoji_id,"background_emoji_id":native.background_emoji_id,
                "accent_color":native.accent_color,"colors":list(native.colors),
                "dark_accent_color":native.dark_accent_color,"dark_colors":native.dark_colors}
    return {"kind":"unrecognized","native_type":type(native).__name__}


def tab_projection(native):
    if native is None:
        return None
    for name,cls in TABS.items():
        if isinstance(native,cls):
            return name
    return {"kind":"unrecognized","native_type":type(native).__name__}


def appearance(entity,full):
    return {"message_color":color_projection(entity.color),
            "profile_color":color_projection(entity.profile_color),
            "emoji_status":emoji_projection(entity.emoji_status),
            "main_tab":tab_projection(full.main_tab)}


async def account_appearance(client,actor,check):
    entity,full=await self_snapshot(client,actor,check)
    return {"user_id":actor,"premium":bool(entity.premium),**appearance(entity,full),
            "basis":"native_full_user_appearance"}


async def chat_appearance(client,entity,actor,check):
    peer,actual,full=await full_chat(client,entity,actor,check)
    if not isinstance(actual,types.Channel):
        raise TelyxError("chat_profile_appearance_unavailable",peer_kind=peer.kind)
    return {"marked_id":peer.marked_id,"peer_kind":peer.kind,**appearance(actual,full),
            "basis":"native_full_chat_appearance"}


async def change_appearance(client,req,method,check,authorize,progress,read,channel=None):
    before=await read()
    is_color=method.endswith("_color_set")
    if is_color:
        field=req.kind+"_color"
        native=(types.PeerColor(req.value.color_id,req.value.background_emoji_id) if req.value is not None else None)
        desired=color_projection(native)
        if channel is None:
            request=functions.account.UpdateColorRequest(for_profile=req.kind=="profile",color=native)
        else:
            request=functions.channels.UpdateColorRequest(channel,for_profile=req.kind=="profile",
                color=native.color if native is not None else None,
                background_emoji_id=native.background_emoji_id if native is not None else None)
    else:
        field="main_tab"
        desired=req.tab
        request=(functions.account.SetMainProfileTabRequest(TABS[req.tab]()) if channel is None
                 else functions.channels.SetMainProfileTabRequest(channel,TABS[req.tab]()))
    authorize()
    check()
    if before[field]==desired:
        return {**before,"transition":"already_in_requested_state"}
    ack=await client(request)
    try:
        check()
        if (not isinstance(ack,(types.Updates,types.UpdatesCombined,types.UpdateShort,types.UpdatesTooLong))
                if is_color and channel is not None else ack is not True):
            raise TelyxError("profile_appearance_ack_unconfirmed")
        progress({"stage":"native_profile_appearance_ack","field":field,"requested":desired,
                  "prior":before[field]})
        after=await read()
        if after[field]!=desired:
            raise TelyxError("profile_appearance_effect_unconfirmed")
        # A custom profile color and a collectible emoji status are
        # mutually exclusive per the native API. Expose the provider side
        # effect, never issue a separate emoji-status mutation.
        preserved={"message_color","profile_color","main_tab","emoji_status"}-{field}
        if field=="profile_color" and (before["emoji_status"] or {}).get("kind")=="collectible":
            preserved.discard("emoji_status")
            if desired["kind"]=="custom" and (after["emoji_status"] or {}).get("kind")=="collectible":
                raise TelyxError("profile_collectible_transition_unconfirmed")
        if any(before[key]!=after[key] for key in preserved):
            raise TelyxError("profile_appearance_other_state_changed")
        authorize()
    except Exception as exc:
        raise native_readback_error("profile_appearance_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified",
            **({"previous_emoji_status":before["emoji_status"]} if after["emoji_status"]!=before["emoji_status"] else {})}


async def change_chat_profile(client,entity,actor,req,method,check,authorize,progress):
    peer,_,channel=chat_context(entity,actor)
    if channel is None:
        raise TelyxError("chat_profile_appearance_unavailable",peer_kind=peer.kind)
    return await change_appearance(client,req,method,check,authorize,progress,
        lambda:chat_appearance(client,entity,actor,check),channel)


def music_projection(doc):
    if not isinstance(doc,types.Document) or type(doc.id) is not int or doc.id==0:
        raise TelyxError("profile_music_document_unconfirmed")
    audio=[attr for attr in doc.attributes if isinstance(attr,types.DocumentAttributeAudio)]
    if len(audio)!=1 or audio[0].voice:
        raise TelyxError("profile_music_audio_required")
    item=audio[0]
    return {"document_id":doc.id,"title":item.title,"performer":item.performer,
            "duration":item.duration,"mime_type":doc.mime_type,"size":doc.size}


async def music_inventory(client,check,offset=0,limit=None):
    # Internal page size only; native total and continuation govern traversal.
    rows=[]
    docs={}
    total=None
    cursor=offset
    def result(complete,reason=None):
        return {"songs":rows,"offset":offset,"total":total,"complete":complete,
                "next_offset":cursor if not complete and reason is None else None,
                "reason":reason,"basis":"native_ordered_profile_music"},docs
    while limit is None or len(rows)<limit:
        size=100 if limit is None else min(100,limit-len(rows))
        response=await uncached(client,lambda h:functions.users.GetSavedMusicRequest(
            types.InputUserSelf(),cursor,size,h),types.users.SavedMusicNotModified,check)
        if not isinstance(response,types.users.SavedMusic):
            raise TelyxError("profile_music_snapshot_unavailable")
        if (type(response.count) is not int or response.count<0 or len(response.documents)>size
                or total is not None and total!=response.count):
            return result(False,"native_music_inventory_changed")
        total=response.count
        if response.documents and cursor+len(response.documents)>total:
            return result(False,"native_music_inventory_changed")
        for doc in response.documents:
            value=music_projection(doc)
            mid=value["document_id"]
            if mid in docs:
                return result(False,"native_music_inventory_changed")
            docs[mid]=doc
            rows.append(value)
        cursor+=len(response.documents)
        if cursor>=total:
            return result(True)
        if not response.documents:
            return result(False,"native_music_inventory_incomplete")
    return result(False)


def source_ids(source):
    if source is None:
        return []
    return sorted({source.marked_id}|({source.saved_peer_id} if source.saved_peer_id is not None else set()))


async def music_source(client,actor,source,check,*,for_save=False):
    entity=await client.get_entity(source.marked_id)
    check()
    peer=describe_peer(entity,actor_id=actor)
    if peer.marked_id!=source.marked_id or peer.representation!="full":
        raise TelyxError("profile_music_source_identity_mismatch")
    message=await client.get_messages(entity,ids=source.message_id)
    check()
    if (not isinstance(message,types.Message) or isinstance(message,types.MessageEmpty)
            or message.id!=source.message_id or peer_id(message.peer_id)!=source.marked_id):
        raise TelyxError("profile_music_source_message_mismatch")
    saved=getattr(message,"saved_peer_id",None)
    observed=peer_id(saved) if saved is not None else None
    # Saved Messages and Monoforum have independent source identities. An
    # ordinary direct-to-self message may omit or repeat the actor identity.
    if peer.kind=="self":
        from .native_saved import saved_source
        derived,_=saved_source(message,actor)
        if derived!=(source.saved_peer_id if source.saved_peer_id is not None else actor):
            raise TelyxError("profile_music_source_context_mismatch")
    elif observed!=source.saved_peer_id:
        raise TelyxError("profile_music_source_context_mismatch")
    if peer.kind=="monoforum" and observed is None:
        raise TelyxError("profile_music_source_context_unconfirmed")
    if not isinstance(message.media,types.MessageMediaDocument):
        raise TelyxError("profile_music_audio_required")
    if for_save:
        # Metadata inspection remains available; republishing a song is a
        # content transfer, so honor the actual native protection state.
        from .native_privacy import verify_transfer_allowed
        await verify_transfer_allowed(client,entity,actor,message,check,fresh_entity=True)
    doc=message.media.document
    return {**music_projection(doc),"source":source.model_dump(),"affected_peer_ids":source_ids(source),
            "basis":"native_profile_music_source"},doc


async def change_music(client,actor,req,check,authorize,progress):
    before,docs=await music_inventory(client,check)
    if not before["complete"]:
        raise TelyxError("profile_music_inventory_incomplete")
    order=list(docs)
    target=req.document_id
    affected=source_ids(req.source)
    result={"document_id":target,"present":req.present,"affected_peer_ids":affected,
            "basis":"native_profile_music_order"}
    desired=[mid for mid in order if mid!=target]
    if req.present:
        anchor=req.after_document_id
        if anchor is not None and anchor not in desired:
            raise TelyxError("profile_music_anchor_not_present")
        desired.insert(0 if anchor is None else desired.index(anchor)+1,target)
    for mid in affected:
        authorize(mid)
    authorize(None)
    doc=docs.get(target)
    if req.source is not None:
        _,doc=await music_source(client,actor,req.source,check,for_save=True)
        if doc.id!=target:
            raise TelyxError("profile_music_document_identity_mismatch")
    for mid in affected:
        authorize(mid)
    authorize(None)
    if desired==order:
        return {**result,"document_ids":order,"transition":"already_in_requested_state"}
    if doc is None:
        raise TelyxError("profile_music_source_required")
    # Both Main and Test accepted a new document with after_id but did not
    # insert it. Adding at the top and moving the existing song each worked.
    # Use those two verified native transitions for a new anchored song.
    # This is one logical operation, not a retry after an uncertain write.
    anchor_id=req.after_document_id
    staged=req.present and target not in docs and anchor_id is not None
    phases=[]
    evidence={"document_id":target,"affected_peer_ids":affected,
              "prior_order":order,"requested_order":desired}
    def authorize_all():
        for mid in affected:
            authorize(mid)
        authorize(None)
        check()
    async def transition(phase,document,anchor,expected):
        authorize_all()
        # Resolve fresh native document references only inside the session.
        ref=utils.get_input_document(document)
        after_ref=utils.get_input_document(anchor) if anchor is not None else None
        ack=await client(functions.account.SaveMusicRequest(ref,unsave=not req.present,after_id=after_ref))
        try:
            check()
            if ack is not True:
                raise TelyxError("profile_music_ack_unconfirmed")
            phases.append({"phase":phase,"acknowledged":True})
            progress({**evidence,"stage":"native_profile_music_ack","phases":phases})
            snapshot,actual=await music_inventory(client,check)
            phases[-1].update(observed_order=list(actual),complete=snapshot["complete"])
            if not snapshot["complete"] or list(actual)!=expected:
                progress({**evidence,"stage":"native_profile_music_partial","phases":phases})
                raise TelyxError("profile_music_order_unconfirmed")
            authorize_all()
            phases[-1]["verified"]=True
            progress({**evidence,"stage":"native_profile_music_verified","phases":phases})
            return actual
        except Exception as exc:
            raise native_readback_error("profile_music_readback_unconfirmed",exc) from None
    if staged:
        docs=await transition("add_first",doc,None,[target]+order)
        try:
            # A second phase rejection cannot erase the confirmed addition.
            # Preserve its readback and never replay this logical operation.
            await transition("move_after",docs[target],docs[anchor_id],desired)
        except Exception as exc:
            raise native_readback_error("profile_music_partial_effect",exc) from None
    else:
        await transition("remove" if not req.present else "save_or_move",doc,
                         docs.get(anchor_id),desired)
    return {**result,"document_ids":desired,"transition":"requested_state_verified",
            "native_phases":len(phases)}


async def read_profile_setting(client,actor,req,method,check):
    if method=="profile_color_catalog":
        return await color_catalog(client,req.kind,check)
    if method=="profile_background_emojis":
        return await background_emojis(client,check)
    if method=="account_profile_appearance_read":
        return await account_appearance(client,actor,check)
    if method=="account_profile_music_list":
        return redact_json((await music_inventory(client,check,req.offset,req.limit))[0])
    if method=="account_profile_music_source":
        return redact_json((await music_source(client,actor,req.source,check))[0])
    raise TelyxError("unknown_profile_setting")


async def change_profile_setting(client,actor,req,method,check,authorize,progress):
    if method=="account_profile_music_set":
        return await change_music(client,actor,req,check,authorize,progress)
    return await change_appearance(client,req,method,check,lambda:authorize(None),progress,
                                   lambda:account_appearance(client,actor,check))
