# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared native notification settings and exact peer/topic exception inventory."""
from datetime import datetime
from hashlib import sha256

from telethon import functions, types

from .config import TelyxError
from .peers import peer_id

NOTIFY_CATEGORIES={"users":types.InputNotifyUsers,"chats":types.InputNotifyChats,
                   "broadcasts":types.InputNotifyBroadcasts}
FLAG_FIELDS=("show_previews","silent","mute_until","stories_muted","stories_hide_sender")
SOUND_FIELDS=("ios_sound","android_sound","other_sound",
              "stories_ios_sound","stories_android_sound","stories_other_sound")
SOUND_GROUPS={"sound":("other_sound","ios_sound","android_sound"),
              "stories_sound":("stories_other_sound","stories_ios_sound","stories_android_sound")}


def mute_stamp(value):
    if value is None:
        return None
    if type(value) is int:
        return value
    return int(value.timestamp())


def fingerprint(value):
    return sha256(bytes(value)).hexdigest() if value is not None else None


def sound_choice(value):
    if value is None:
        return {"kind":"inherit"}
    if isinstance(value,types.NotificationSoundDefault):
        return {"kind":"default"}
    if isinstance(value,types.NotificationSoundNone):
        return {"kind":"none"}
    if isinstance(value,types.NotificationSoundRingtone):
        return {"kind":"ringtone","document_id":value.id}
    if isinstance(value,types.NotificationSoundLocal):
        # Local sound data is platform-specific; don't expose its payload.
        return {"kind":"local"}
    return {"kind":"unrecognized","native_type":type(value).__name__}


def notification_projection(notify):
    if not isinstance(notify,types.PeerNotifySettings):
        raise TelyxError("dialog_notification_snapshot_unavailable")
    return {"notifications":{name:mute_stamp(getattr(notify,name)) if name=="mute_until"
                             else getattr(notify,name) for name in FLAG_FIELDS},
            "notification_sound_fingerprints":{name:fingerprint(getattr(notify,name)) for name in SOUND_FIELDS},
            "notification_sounds":{name:sound_choice(getattr(notify,name)) for name in SOUND_FIELDS}}


def input_sound(value):
    if value=="inherit":
        return None
    if value=="default":
        return types.NotificationSoundDefault()
    if value=="none":
        return types.NotificationSoundNone()
    return types.NotificationSoundRingtone(value)


def notification_patch(before,notify,options):
    options=dict(options)
    if "mute_until" in options:
        raw=options["mute_until"]
        options["mute_until"]=0 if raw=="off" else 2147483647 if raw=="forever" else int(
            datetime.fromisoformat(raw).timestamp())
    expected={**before["notifications"],**{k:v for k,v in options.items() if k in FLAG_FIELDS}}
    sounds={key:input_sound(options[key]) if key in options else getattr(notify,fields[0])
            for key,fields in SOUND_GROUPS.items()}
    settings=types.InputPeerNotifySettings(**{k:v for k,v in expected.items() if v is not None},**sounds)
    def matches(actual):
        if not all(actual["notifications"].get(k)==v or
                   (k=="mute_until" and v==0 and actual["notifications"].get(k) is None)
                   for k,v in expected.items()):
            return False
        old=before["notification_sound_fingerprints"]
        new=actual["notification_sound_fingerprints"]
        for key,(other,*platforms) in SOUND_GROUPS.items():
            if key not in options:
                if any(new[k]!=old[k] for k in (other,*platforms)):
                    return False
                continue
            desired=fingerprint(sounds[key])
            if new[other]!=desired:
                return False
            # The native input exposes one sound per message/story family,
            # whereas readback has three platforms. Permit only unchanged or
            # explicitly requested values on the other platforms; report the
            # actual platform-specific readback rather than invent playback.
            if any(new[k] not in (old[k],desired) for k in platforms):
                return False
        return True
    return settings,matches


def notification_ack_evidence(before,options):
    # Persist typed selections and safe fingerprints, never local sound
    # payloads. Acknowledgement is not proof of the post-effect state.
    return {"stage":"native_notification_ack","requested":dict(options),
            "prior_flags":before["notifications"],
            "prior_sound_fingerprints":before["notification_sound_fingerprints"]}


async def notification_exceptions(client,req,check):
    selector=NOTIFY_CATEGORIES[req.category]() if req.category is not None else None
    response=await client(functions.account.GetNotifyExceptionsRequest(
        compare_sound=req.compare_sound,compare_stories=req.compare_stories,peer=selector))
    check()
    if isinstance(response,(types.Updates,types.UpdatesCombined)):
        updates=response.updates
    elif isinstance(response,types.UpdateShort):
        updates=[response.update]
    else:
        raise TelyxError("notification_exceptions_snapshot_unavailable")
    entries={}
    complete=True
    for update in updates:
        if not isinstance(update,types.UpdateNotifySettings):
            complete=False
            continue
        native=update.peer
        topic_id=None
        if isinstance(native,types.NotifyForumTopic):
            marked_id=peer_id(native.peer)
            topic_id=native.top_msg_id
            if not isinstance(native.peer,(types.PeerChannel,types.PeerUser)) or type(topic_id) is not int or topic_id<=0:
                raise TelyxError("notification_exception_identity_unconfirmed")
        elif isinstance(native,types.NotifyPeer):
            marked_id=peer_id(native.peer)
        elif isinstance(native,types.NotifyCommunity):
            marked_id=peer_id(types.PeerChannel(native.community_id))
        else:
            complete=False
            continue
        key=(marked_id,topic_id)
        row={"marked_id":marked_id,**({"topic_id":topic_id} if topic_id is not None else {}),
             **notification_projection(update.notify_settings)}
        if key in entries and entries[key]!=row:
            raise TelyxError("notification_exception_identity_unconfirmed")
        entries[key]=row
    return {"exceptions":list(entries.values()),"complete":complete,
            "category":req.category,"compare_sound":req.compare_sound,
            "compare_stories":req.compare_stories,"basis":"native_notification_exceptions"}
