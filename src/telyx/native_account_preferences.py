# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native reaction preferences, top-peer ratings and private contact notes."""
from copy import copy
from math import isfinite
from types import SimpleNamespace

from telethon import functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .diagnostic import native_readback_error
from .message_content import native_entities, projected_entities, verify_content, redact_projected_links
from .native_account import contact_reference
from .native_notifications import fingerprint, input_sound, sound_choice
from .native_updates import reaction_summary
from .peers import peer_id
from .values import digest


PREFERENCE_READS = {"account_default_reaction_read", "account_reaction_notifications_read",
                    "top_peers_read", "contact_note_read"}
PREFERENCE_MUTATIONS = {"account_default_reaction_set", "account_reaction_notifications_set",
                        "top_peers_set", "top_peer_reset", "contact_note_set"}
AUDIENCES = {"all":types.ReactionNotificationsFromAll, "contacts":types.ReactionNotificationsFromContacts}
AUDIENCE_FIELDS = {"messages":"messages_notify_from","stories":"stories_notify_from",
                   "poll_votes":"poll_votes_notify_from"}
CATEGORIES = {key:getattr(types,"TopPeerCategory"+suffix) for key,suffix in (
    ("correspondents","Correspondents"),("bots_pm","BotsPM"),("bots_inline","BotsInline"),
    ("phone_calls","PhoneCalls"),("forward_users","ForwardUsers"),("forward_chats","ForwardChats"),
    ("groups","Groups"),("channels","Channels"),("bots_app","BotsApp"),("bots_guestchat","BotsGuestChat"))}


async def read_default_reaction(client,check):
    response=await client(functions.help.GetConfigRequest())
    check()
    if not isinstance(response,types.Config):
        raise TelyxError("default_reaction_snapshot_unavailable")
    native=response.reactions_default
    return {"reaction":reaction_summary(native) if native is not None else None,
            "basis":"native_config_default_reaction"}


async def change_default_reaction(client,req,check,authorize,progress):
    before=await read_default_reaction(client,check)
    value=req.reaction
    native=(types.ReactionEmoji(value.emoji) if value.kind=="emoji"
            else types.ReactionCustomEmoji(value.document_id))
    expected=reaction_summary(native)
    authorize(None)
    check()
    if before["reaction"]==expected:
        return {**before,"transition":"already_in_requested_state"}
    ack=await client(functions.messages.SetDefaultReactionRequest(native))
    try:
        check()
        if ack is not True:
            raise TelyxError("default_reaction_ack_unconfirmed")
        progress({"stage":"native_default_reaction_ack","requested":expected,"prior":before["reaction"]})
        after=await read_default_reaction(client,check)
        if after["reaction"]!=expected:
            raise TelyxError("default_reaction_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise native_readback_error("default_reaction_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified"}


def reaction_notification_projection(native):
    if not isinstance(native,types.ReactionsNotifySettings):
        raise TelyxError("reaction_notification_snapshot_unavailable")
    def audience(value):
        if value is None:
            return "off"
        for name,cls in AUDIENCES.items():
            if isinstance(value,cls):
                return name
        return {"kind":"unrecognized","native_type":type(value).__name__}
    return {"audiences":{key:audience(getattr(native,field)) for key,field in AUDIENCE_FIELDS.items()},
            "audience_fingerprints":{key:fingerprint(getattr(native,field)) for key,field in AUDIENCE_FIELDS.items()},
            "show_previews":native.show_previews,"sound":sound_choice(native.sound),
            "sound_fingerprint":fingerprint(native.sound),"basis":"native_reaction_notifications"}


async def read_reaction_notifications(client,check):
    native=await client(functions.account.GetReactionsNotifySettingsRequest())
    check()
    return reaction_notification_projection(native),native


async def change_reaction_notifications(client,req,check,authorize,progress):
    before,native=await read_reaction_notifications(client,check)
    settings=copy(native)
    for key,value in req.value.items():
        if key in AUDIENCE_FIELDS:
            setattr(settings,AUDIENCE_FIELDS[key],None if value=="off" else AUDIENCES[value]())
        elif key=="sound":
            settings.sound=input_sound(value)
        else:
            settings.show_previews=value
    expected=reaction_notification_projection(settings)
    authorize(None)
    check()
    if before==expected:
        return {**before,"transition":"already_in_requested_state"}
    ack=await client(functions.account.SetReactionsNotifySettingsRequest(settings))
    try:
        check()
        observed=reaction_notification_projection(ack)
        progress({"stage":"native_reaction_notifications_ack","requested":dict(req.value),
                  "prior_audiences":before["audiences"],"prior_show_previews":before["show_previews"],
                  "prior_sound_fingerprint":before["sound_fingerprint"]})
        if observed!=expected:
            raise TelyxError("reaction_notification_ack_unconfirmed")
        after,_=await read_reaction_notifications(client,check)
        if after!=expected:
            raise TelyxError("reaction_notification_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise native_readback_error("reaction_notification_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified"}


async def top_peer_page(client,category,offset,limit,check):
    response=await client(functions.contacts.GetTopPeersRequest(
        offset=offset,limit=limit,hash=0,**{category:True}))
    check()
    base={"category":category,"offset":offset,"basis":"native_top_peers"}
    if isinstance(response,types.contacts.TopPeersDisabled):
        return {**base,"enabled":False,"peers":[],"total":0,"complete":True,"next_offset":None}
    if not isinstance(response,types.contacts.TopPeers):
        raise TelyxError("top_peers_snapshot_unavailable")
    entries=response.categories
    if not entries:
        # Native enabled state is known; a missing category is not proof
        # of an exhaustive inventory or of a particular peer's absence.
        return {**base,"enabled":True,"peers":[],"total":None,"complete":False,
                "next_offset":None,"reason":"native_top_peer_category_unavailable"}
    if (len(entries)!=1 or not isinstance(entries[0],types.TopPeerCategoryPeers)
            or not isinstance(entries[0].category,CATEGORIES[category])):
        raise TelyxError("top_peer_category_mismatch")
    entry=entries[0]
    rows={}
    for row in entry.peers:
        if not isinstance(row,types.TopPeer) or not isfinite(row.rating):
            raise TelyxError("top_peer_identity_unconfirmed")
        mid=peer_id(row.peer)
        if mid in rows:
            raise TelyxError("top_peer_identity_unconfirmed")
        rows[mid]={"marked_id":mid,"rating":row.rating}
    end=offset+len(rows)
    if type(entry.count) is not int or entry.count<0 or (rows and end>entry.count):
        raise TelyxError("top_peer_page_inconsistent")
    complete=end>=entry.count
    return {**base,"enabled":True,"peers":list(rows.values()),"total":entry.count,
            "complete":complete,"next_offset":end if rows and not complete else None,
            **({"reason":"native_top_peer_page_incomplete"} if not complete and not rows else {})}


async def change_top_peers(client,req,check,authorize,progress):
    before=await top_peer_page(client,"correspondents",0,1,check)
    authorize(None)
    check()
    if before["enabled"]==req.enabled:
        return {"enabled":req.enabled,"transition":"already_in_requested_state","basis":"native_top_peers"}
    ack=await client(functions.contacts.ToggleTopPeersRequest(req.enabled))
    try:
        check()
        if ack is not True:
            raise TelyxError("top_peers_ack_unconfirmed")
        progress({"stage":"native_top_peers_ack","enabled":req.enabled,"prior_enabled":before["enabled"]})
        after=await top_peer_page(client,"correspondents",0,1,check)
        if after["enabled"]!=req.enabled:
            raise TelyxError("top_peers_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise native_readback_error("top_peers_readback_unconfirmed",exc) from None
    return {"enabled":req.enabled,"transition":"requested_state_verified","basis":"native_top_peers"}


async def top_peer_rating(client,req,check):
    offset=0
    seen=set()
    total=None
    while offset is not None:
        page=await top_peer_page(client,req.category,offset,100,check)
        if not page["enabled"]:
            return {"enabled":False,"rating":None,"present":False}
        if total is not None and page["total"]!=total:
            raise TelyxError("top_peer_inventory_changed")
        total=page["total"]
        for row in page["peers"]:
            mid=row["marked_id"]
            if mid in seen:
                raise TelyxError("top_peer_inventory_changed")
            seen.add(mid)
            if mid==req.marked_id:
                return {"enabled":True,"rating":row["rating"],"present":True}
        if page["complete"]:
            return {"enabled":True,"rating":None,"present":False}
        offset=page["next_offset"]
    raise TelyxError("top_peer_inventory_incomplete")


async def reset_top_peer(client,req,check,authorize,progress):
    authorize(req.marked_id)
    before=await top_peer_rating(client,req,check)
    authorize(req.marked_id)
    check()
    result={"category":req.category,"marked_id":req.marked_id,"basis":"native_top_peers"}
    if not before["enabled"]:
        raise TelyxError("top_peer_ratings_disabled")
    if not before["present"] or before["rating"]==0:
        return {**result,**before,"transition":"already_in_requested_state"}
    entity=await client.get_entity(req.marked_id)
    check()
    if peer_id(entity)!=req.marked_id:
        raise TelyxError("top_peer_identity_unconfirmed")
    try:
        selected=utils.get_input_peer(entity,allow_self=False)
    except (TypeError,ValueError):
        raise TelyxError('top_peer_reference_unavailable') from None
    if peer_id(selected)!=req.marked_id:
        raise TelyxError("top_peer_identity_unconfirmed")
    authorize(req.marked_id)
    authorize(None)
    ack=await client(functions.contacts.ResetTopPeerRatingRequest(CATEGORIES[req.category](),selected))
    try:
        check()
        if ack is not True:
            raise TelyxError("top_peer_reset_ack_unconfirmed")
        progress({"stage":"native_top_peer_reset_ack","affected_peer_ids":[req.marked_id],
                  "category":req.category,"prior_rating":before["rating"]})
        after=await top_peer_rating(client,req,check)
        if not after["enabled"] or (after["present"] and after["rating"]!=0):
            raise TelyxError("top_peer_reset_effect_unconfirmed")
        authorize(req.marked_id)
    except Exception as exc:
        raise native_readback_error("top_peer_reset_readback_unconfirmed",exc) from None
    return {**result,**after,"transition":"requested_state_verified"}


async def note_snapshot(client,actor,req,check):
    subject=await contact_reference(client,actor,req.marked_id,check)
    response=await client(functions.users.GetFullUserRequest(subject))
    check()
    if (not isinstance(response,types.users.UserFull) or
            not isinstance(response.full_user,types.UserFull) or response.full_user.id!=req.marked_id):
        raise TelyxError("contact_note_identity_unconfirmed")
    matches=[row for row in response.users if getattr(row,"id",None)==req.marked_id]
    if (len(matches)!=1 or not isinstance(matches[0],types.User)
            or matches[0].min or matches[0].deleted):
        raise TelyxError("contact_note_identity_unconfirmed")
    note=response.full_user.note
    if note is not None and not isinstance(note,types.TextWithEntities):
        raise TelyxError("contact_note_snapshot_unavailable")
    note=note if note is not None else types.TextWithEntities("",[])
    return subject,bool(matches[0].contact),note


def note_related(note):
    return sorted({item.user_id for item in note.entities
                   if isinstance(item,types.MessageEntityMentionName)})


def note_evidence(note):
    return {"present":bool(note.text),"note_sha256":digest({"text":note.text,
            "entities":projected_entities(note.entities)}),"entity_count":len(note.entities)}


async def read_note(client,actor,req,check):
    _,contact,note=await note_snapshot(client,actor,req,check)
    return redact_json(redact_projected_links({"marked_id":req.marked_id,"is_contact":contact,
        "text":note.text,"entities":projected_entities(note.entities,note.text),
        "affected_peer_ids":note_related(note),"basis":"native_private_contact_note"}))


async def change_note(client,actor,req,check,authorize,progress):
    authorize(req.marked_id)
    subject,contact,before=await note_snapshot(client,actor,req,check)
    if not contact:
        raise TelyxError("contact_note_requires_existing_contact")
    def matches(note):
        try:
            verify_content(SimpleNamespace(raw_text=note.text,entities=note.entities),
                           req.text,req.entities,error_kind="contact_note_effect_unconfirmed")
        except TelyxError:
            return False
        return True
    desired=types.TextWithEntities(req.text,native_entities(req.entities) or [])
    affected=sorted({req.marked_id,*note_related(before),*note_related(desired)})
    for mid in affected:
        authorize(mid)
    authorize(None)
    check()
    result={"marked_id":req.marked_id,"affected_peer_ids":affected,"basis":"native_private_contact_note"}
    if matches(before):
        return {**result,**note_evidence(before),"transition":"already_in_requested_state"}
    progress({"stage":"contact_note_effect_intent","affected_peer_ids":affected,
              "prior":note_evidence(before),"requested":note_evidence(desired)})
    ack=await client(functions.contacts.UpdateContactNoteRequest(subject,desired))
    try:
        check()
        if ack is not True:
            raise TelyxError("contact_note_ack_unconfirmed")
        progress({"stage":"native_contact_note_ack","affected_peer_ids":affected,
                  "prior":note_evidence(before),"requested":note_evidence(desired)})
        _,contact,after=await note_snapshot(client,actor,req,check)
        if not contact or not matches(after):
            raise TelyxError("contact_note_effect_unconfirmed")
        affected=sorted({*affected,*note_related(after)})
        for mid in affected:
            authorize(mid)
        result["affected_peer_ids"]=affected
    except Exception as exc:
        raise native_readback_error("contact_note_readback_unconfirmed",exc) from None
    return {**result,**note_evidence(after),"transition":"requested_state_verified"}


async def read_account_preference(client,actor,req,method,check):
    if method=="account_default_reaction_read":
        return await read_default_reaction(client,check)
    if method=="account_reaction_notifications_read":
        return (await read_reaction_notifications(client,check))[0]
    if method=="top_peers_read":
        return await top_peer_page(client,req.category,req.offset,req.limit,check)
    if method=="contact_note_read":
        return await read_note(client,actor,req,check)
    raise TelyxError("unknown_account_setting")


async def change_account_preference(client,actor,req,method,check,authorize,progress):
    if method=="account_default_reaction_set":
        return await change_default_reaction(client,req,check,authorize,progress)
    if method=="account_reaction_notifications_set":
        return await change_reaction_notifications(client,req,check,authorize,progress)
    if method=="top_peers_set":
        return await change_top_peers(client,req,check,authorize,progress)
    if method=="top_peer_reset":
        return await reset_top_peer(client,req,check,authorize,progress)
    if method=="contact_note_set":
        return await change_note(client,actor,req,check,authorize,progress)
    raise TelyxError("unknown_account_setting")
