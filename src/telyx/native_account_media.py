# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native account media preferences and saved notification sound inventory."""
from telethon import functions, types, utils

from .config import TelyxError
from .peers import peer_id

MEDIA_READS = {"account_autosave_read", "account_ringtones_list"}
MEDIA_MUTATIONS = {"account_autosave_set"}
CATEGORIES = ("users", "chats", "broadcasts")


def settings(native):
    if not isinstance(native, types.AutoSaveSettings):
        raise TelyxError("autosave_settings_unconfirmed")
    return {"photos": bool(native.photos), "videos": bool(native.videos),
            "video_max_size": native.video_max_size}


async def autosave_snapshot(client, check):
    response = await client(functions.account.GetAutoSaveSettingsRequest())
    check()
    if not isinstance(response, types.account.AutoSaveSettings):
        raise TelyxError("autosave_snapshot_unconfirmed")
    exceptions = {}
    for entry in response.exceptions:
        if not isinstance(entry, types.AutoSaveException):
            raise TelyxError("autosave_exception_unconfirmed")
        mid = peer_id(entry.peer)
        if mid in exceptions:
            raise TelyxError("autosave_exception_identity_unconfirmed")
        exceptions[mid] = {"marked_id": mid, **settings(entry.settings)}
    return {"categories": {name: settings(getattr(response, name + "_settings")) for name in CATEGORIES},
            "exceptions": list(exceptions.values()), "basis": "native_account_autosave"}


async def read_media_setting(client, req, method, check):
    if method == "account_autosave_read":
        return await autosave_snapshot(client, check)
    response = await client(functions.account.GetSavedRingtonesRequest(0))
    check()
    if not isinstance(response, types.account.SavedRingtones):
        raise TelyxError("ringtone_inventory_unconfirmed")
    rows = []
    for doc in response.ringtones:
        if not isinstance(doc, types.Document):
            raise TelyxError("ringtone_document_unconfirmed")
        attrs = [a for a in doc.attributes if isinstance(a, types.DocumentAttributeAudio)]
        rows.append({"document_id": doc.id, "mime_type": doc.mime_type, "size": doc.size,
                     "duration_seconds": attrs[0].duration if len(attrs) == 1 else None})
    if len({r["document_id"] for r in rows}) != len(rows):
        raise TelyxError("ringtone_document_identity_unconfirmed")
    return {"ringtones": rows, "complete": True, "basis": "native_saved_ringtones"}


async def change_autosave(client, req, check, authorize):
    before = await autosave_snapshot(client, check)
    selected = req.marked_id
    selector = {"category":req.category}
    flags = {req.category:True}
    if selected is not None:
        authorize(selected)
        entity = await client.get_entity(selected)
        check()
        if peer_id(entity)!=selected:
            raise TelyxError("autosave_peer_identity_unconfirmed")
        if isinstance(entity,types.User):
            category="users"
        elif isinstance(entity,types.Chat) or isinstance(entity,types.Channel) and not entity.broadcast:
            category="chats"
        elif isinstance(entity,types.Channel):
            category="broadcasts"
        else:
            raise TelyxError("autosave_peer_representation_unavailable")
        flags={"peer":utils.get_input_peer(entity)}
        selector={"marked_id":selected}
        prior=next(({k:v for k,v in row.items() if k!="marked_id"}
                    for row in before["exceptions"] if row["marked_id"]==selected),None)
        baseline=prior if prior is not None else before["categories"][category]
    else:
        baseline=prior=before["categories"][req.category]
    desired = {**baseline, **req.value.model_dump(exclude_none=True)}
    authorize(selected)
    if desired == prior:
        return {**selector, **prior, "transition": "already_in_requested_state",
                "basis": "native_account_autosave"}
    check()
    ack = await client(functions.account.SaveAutoSaveSettingsRequest(
        types.AutoSaveSettings(**desired), **flags))
    try:
        check()
        if ack is not True:
            raise TelyxError("autosave_ack_unconfirmed")
        after = await autosave_snapshot(client, check)
        actual=(next(({k:v for k,v in row.items() if k!="marked_id"} for row in after["exceptions"]
                      if row["marked_id"]==selected),None) if selected is not None else after["categories"][req.category])
        if actual != desired:
            raise TelyxError("autosave_effect_unconfirmed")
        authorize(selected)
    except Exception as exc:
        raise TelyxError("autosave_readback_unconfirmed", error_type=type(exc).__name__,
                         reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return {**selector, **desired, "transition": "requested_state_verified",
            "basis": "native_account_autosave"}
