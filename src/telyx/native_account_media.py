# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native account media preferences and saved notification sound inventory."""
from telethon import errors, functions, types, utils

from .config import TelyxError
from .diagnostic import exception_details
from .peers import peer_id
from .native_account import self_snapshot

MEDIA_READS = {"account_autosave_read", "account_autodownload_read", "account_ringtones_list", "account_profile_photos_list"}
MEDIA_MUTATIONS = {"account_autosave_set", "account_autodownload_set", "account_profile_photo_upload",
                   "account_profile_photo_select", "account_profile_photo_delete",
                   "account_ringtone_upload", "account_ringtone_remove"}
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


def native_identifier(value, kind):
    identifier = getattr(value, "id", None)
    if type(identifier) is not int or identifier == 0:
        raise TelyxError(kind)
    return identifier


def photo_metadata(photo):
    if not isinstance(photo, types.Photo):
        raise TelyxError("profile_photo_identity_unconfirmed")
    return {"photo_id": native_identifier(photo, "profile_photo_identity_unconfirmed"),
            "date": photo.date.isoformat() if photo.date is not None else None,
            "has_video": bool(photo.video_sizes)}


async def profile_photo_state(client, actor, check):
    user, full = await self_snapshot(client, actor, check)
    current = user.photo
    if isinstance(current, types.UserProfilePhoto):
        current_id = current.photo_id
    elif current is None or isinstance(current, types.UserProfilePhotoEmpty):
        current_id = None
    else:
        raise TelyxError("profile_photo_identity_unconfirmed")
    photo = full.profile_photo
    if isinstance(photo, types.Photo):
        if photo.id != current_id:
            raise TelyxError("profile_photo_identity_unconfirmed")
    elif photo is not None and not isinstance(photo, types.PhotoEmpty):
        raise TelyxError("profile_photo_identity_unconfirmed")
    fallback = full.fallback_photo
    if fallback is not None and not isinstance(fallback, (types.Photo, types.PhotoEmpty)):
        raise TelyxError("profile_photo_identity_unconfirmed")
    return {"current_photo_id": current_id,
            "fallback_photo_id": fallback.id if isinstance(fallback, types.Photo) else None}, {
                p.id:p for p in (photo, fallback) if isinstance(p, types.Photo)}


async def photo_page(client, check, offset, limit):
    response = await client(functions.photos.GetUserPhotosRequest(
        types.InputUserSelf(), offset=offset, max_id=0, limit=limit))
    check()
    if not isinstance(response, (types.photos.Photos, types.photos.PhotosSlice)):
        raise TelyxError("profile_photo_inventory_unconfirmed")
    rows = {}
    for photo in response.photos:
        identifier = native_identifier(photo, "profile_photo_identity_unconfirmed")
        if not isinstance(photo, (types.Photo, types.PhotoEmpty)) or identifier in rows:
            raise TelyxError("profile_photo_inventory_unconfirmed")
        rows[identifier] = photo
    next_offset = offset + len(rows)
    if isinstance(response, types.photos.PhotosSlice):
        total = response.count
        if type(total) is not int or total < 0 or (rows and next_offset > total):
            raise TelyxError("profile_photo_inventory_unconfirmed")
        complete = next_offset >= total
        if not complete and not rows:
            raise TelyxError("profile_photo_inventory_incomplete")
    else:
        # Photos is the non-sliced result, not an inferred short page.
        total, complete = None, True
    return rows, None if complete else next_offset, total


async def find_owned_photo(client, actor, check, photo_id):
    state, known = await profile_photo_state(client, actor, check)
    if photo_id in known:
        return state, known[photo_id]
    offset, seen, expected_total = 0, set(), None
    while offset is not None:
        rows, offset, total = await photo_page(client, check, offset, 100)
        if (seen.intersection(rows) or
                total is not None and expected_total is not None and total != expected_total):
            raise TelyxError("profile_photo_inventory_changed")
        if total is not None:
            expected_total = total
        seen.update(rows)
        if photo_id in rows:
            photo = rows[photo_id]
            if not isinstance(photo, types.Photo):
                raise TelyxError("profile_photo_reference_unavailable")
            return state, photo
    if expected_total is not None and len(seen) != expected_total:
        raise TelyxError("profile_photo_inventory_changed")
    latest, _ = await profile_photo_state(client,actor,check)
    if latest != state:
        raise TelyxError("profile_photo_inventory_changed")
    if photo_id in state.values():
        raise TelyxError("profile_photo_reference_unavailable")
    return state, None


async def read_photos(client, actor, req, check):
    state, known = await profile_photo_state(client, actor, check)
    rows, next_offset, total = await photo_page(client, check, req.offset, req.limit)
    return {**state, "photos":[photo_metadata(p) if isinstance(p,types.Photo)
                               else {"photo_id":p.id,"representation":"empty"} for p in rows.values()],
            "offset":req.offset,"next_offset":next_offset,"total":total,
            "current":photo_metadata(known[state["current_photo_id"]])
                      if state["current_photo_id"] in known else None,
            "fallback":photo_metadata(known[state["fallback_photo_id"]])
                       if state["fallback_photo_id"] in known else None,
            "basis":"native_own_profile_photos"}


async def upload_account_file(client, req, check, authorize):
    check()
    authorize(None)
    async with req.open_content() as stream:
        uploaded = await client.upload_file(stream, file_name=req.filename, file_size=req.content_ref.size)
    check()
    authorize(None)
    if not isinstance(uploaded, (types.InputFile, types.InputFileBig)):
        raise TelyxError("account_file_upload_unconfirmed")
    return uploaded


async def change_profile_photo(client, actor, req, method, check, authorize, progress):
    if method == "account_profile_photo_upload":
        before, _ = await profile_photo_state(client, actor, check)
        uploaded = await upload_account_file(client,req,check,authorize)
        options = {"video":uploaded,"video_start_ts":req.video_start_ts} if req.kind=="video" else {"file":uploaded}
        request = functions.photos.UploadProfilePhotoRequest(fallback=req.fallback, **options)
    else:
        before, photo = await find_owned_photo(client,actor,check,req.photo_id)
        authorize(None)
        if method == "account_profile_photo_delete":
            if photo is None:
                return {**before,"photo_id":req.photo_id,"transition":"already_in_requested_state",
                        "basis":"native_own_profile_photos"}
            check()
            ack = await client(functions.photos.DeletePhotosRequest([utils.get_input_photo(photo)]))
            try:
                check()
                if ack != [req.photo_id]:
                    raise TelyxError("profile_photo_delete_ack_unconfirmed")
                progress({"stage":"native_photo_delete_ack","photo_id":req.photo_id})
                after, remaining = await find_owned_photo(client,actor,check,req.photo_id)
                if remaining is not None or req.photo_id in after.values():
                    raise TelyxError("profile_photo_effect_unconfirmed")
                authorize(None)
            except Exception as exc:
                raise media_readback_error("profile_photo_delete_readback_unconfirmed",exc) from None
            return {**after,"photo_id":req.photo_id,"transition":"requested_state_verified",
                    "basis":"native_own_profile_photos"}
        if photo is None:
            raise TelyxError("profile_photo_not_found")
        field = "fallback_photo_id" if req.fallback else "current_photo_id"
        if before[field] == req.photo_id:
            return {**before,"photo_id":req.photo_id,"transition":"already_in_requested_state",
                    "basis":"native_own_profile_photos"}
        request = functions.photos.UpdateProfilePhotoRequest(utils.get_input_photo(photo), fallback=req.fallback)
    check()
    authorize(None)
    ack = await client(request)
    try:
        check()
        if not isinstance(ack, types.photos.Photo):
            raise TelyxError("profile_photo_ack_unconfirmed")
        row = photo_metadata(ack.photo)
        identifier = row["photo_id"]
        if method == "account_profile_photo_select" and identifier != req.photo_id:
            raise TelyxError("profile_photo_ack_unconfirmed")
        progress({"stage":"native_profile_photo_ack","photo_id":identifier,"fallback":req.fallback})
        after, _ = await profile_photo_state(client, actor, check)
        field = "fallback_photo_id" if req.fallback else "current_photo_id"
        if after[field] != identifier:
            raise TelyxError("profile_photo_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise media_readback_error("profile_photo_readback_unconfirmed",exc) from None
    return {**after, **row, "fallback":req.fallback,"transition":"requested_state_verified",
            "basis":"native_own_profile_photos"}


def ringtone_metadata(doc):
    if not isinstance(doc, types.Document):
        raise TelyxError("ringtone_document_unconfirmed")
    attrs = [a for a in doc.attributes if isinstance(a, types.DocumentAttributeAudio)]
    return {"document_id":native_identifier(doc,"ringtone_document_identity_unconfirmed"),
            "mime_type":doc.mime_type,"size":doc.size,
            "duration_seconds":attrs[0].duration if len(attrs)==1 else None}


async def ringtone_snapshot(client, check):
    response = await client(functions.account.GetSavedRingtonesRequest(0))
    check()
    if not isinstance(response, types.account.SavedRingtones):
        raise TelyxError("ringtone_inventory_unconfirmed")
    result = {}
    for doc in response.ringtones:
        identifier = ringtone_metadata(doc)["document_id"]
        if identifier in result:
            raise TelyxError("ringtone_document_identity_unconfirmed")
        result[identifier] = doc
    return result


def media_readback_error(kind, exc):
    details = exception_details(exc)
    if isinstance(exc,errors.RPCError):
        details["provider_error"] = type(exc).__name__
        if type(exc.code) is int:
            details["provider_code"] = exc.code
        if type(getattr(exc,"seconds",None)) is int:
            details["retry_after"] = exc.seconds
        if getattr(exc,"request",None) is not None:
            details["provider_request"] = type(exc.request).__name__
    return TelyxError(kind, **details,
                      reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed")


async def change_ringtone(client, req, method, check, authorize, progress):
    before = await ringtone_snapshot(client,check)
    authorize(None)
    if method=="account_ringtone_remove":
        doc = before.get(req.document_id)
        if doc is None:
            return {"document_id":req.document_id,"transition":"already_in_requested_state",
                    "basis":"native_saved_ringtones"}
        check()
        ack = await client(functions.account.SaveRingtoneRequest(utils.get_input_document(doc), unsave=True))
        try:
            check()
            if not isinstance(ack,types.account.SavedRingtone):
                raise TelyxError("ringtone_remove_ack_unconfirmed")
            progress({"stage":"native_ringtone_remove_ack","document_id":req.document_id})
            after = await ringtone_snapshot(client,check)
            if req.document_id in after:
                raise TelyxError("ringtone_effect_unconfirmed")
            authorize(None)
        except Exception as exc:
            raise media_readback_error("ringtone_remove_readback_unconfirmed",exc) from None
        return {"document_id":req.document_id,"transition":"requested_state_verified",
                "basis":"native_saved_ringtones"}
    uploaded = await upload_account_file(client,req,check,authorize)
    doc = await client(functions.account.UploadRingtoneRequest(uploaded,req.filename,req.mime_type))
    try:
        check()
        original = ringtone_metadata(doc)["document_id"]
        progress({"stage":"native_ringtone_upload_ack","uploaded_document_id":original})
        authorize(None)
        ack = await client(functions.account.SaveRingtoneRequest(utils.get_input_document(doc),unsave=False))
        check()
        if isinstance(ack,types.account.SavedRingtoneConverted):
            identifier = ringtone_metadata(ack.document)["document_id"]
            converted = True
        elif isinstance(ack,types.account.SavedRingtone):
            identifier,converted = original,False
        else:
            raise TelyxError("ringtone_save_ack_unconfirmed")
        progress({"stage":"native_ringtone_save_ack","uploaded_document_id":original,
                  "document_id":identifier,"converted":converted})
        after = await ringtone_snapshot(client,check)
        if identifier not in after:
            raise TelyxError("ringtone_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        # Upload and save are separate provider effects. A rejected/unknown
        # second stage must not erase the accepted upload or enable replay.
        raise media_readback_error("ringtone_save_unconfirmed",exc) from None
    return {**ringtone_metadata(after[identifier]),"uploaded_document_id":original,
            "converted":converted,"transition":"requested_state_verified",
            "basis":"native_saved_ringtones"}


async def read_media_setting(client, actor, req, method, check):
    if method == "account_autosave_read":
        return await autosave_snapshot(client, check)
    if method == "account_autodownload_read":
        return await autodownload_snapshot(client, check)
    if method == "account_profile_photos_list":
        return await read_photos(client,actor,req,check)
    result=await ringtone_snapshot(client,check)
    return {"ringtones":[ringtone_metadata(doc) for doc in result.values()],
            "complete":True,"basis":"native_saved_ringtones"}


async def change_media_setting(client,actor,req,method,check,authorize,progress):
    if method == "account_autosave_set":
        return await change_autosave(client,req,check,authorize)
    if method == "account_autodownload_set":
        return await change_autodownload(client,req,check,authorize)
    if method.startswith("account_profile_photo_"):
        return await change_profile_photo(client,actor,req,method,check,authorize,progress)
    return await change_ringtone(client,req,method,check,authorize,progress)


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


DOWNLOAD_PRESETS=("low","medium","high")
DOWNLOAD_FLAGS=("disabled","video_preload_large","audio_preload_next","phonecalls_less_data","stories_preload")
DOWNLOAD_NUMBERS=("photo_size_max","video_size_max","file_size_max","video_upload_maxbitrate",
                  "small_queue_active_operations_max","large_queue_active_operations_max")


def download_settings(native):
    if not isinstance(native,types.AutoDownloadSettings):
        raise TelyxError("autodownload_settings_unconfirmed")
    result={name:getattr(native,name) for name in DOWNLOAD_NUMBERS}
    if any(type(value) is not int for value in result.values()):
        raise TelyxError("autodownload_settings_unconfirmed")
    result.update({name:bool(getattr(native,name)) for name in DOWNLOAD_FLAGS})
    return result


async def autodownload_snapshot(client,check):
    response=await client(functions.account.GetAutoDownloadSettingsRequest())
    check()
    if not isinstance(response,types.account.AutoDownloadSettings):
        raise TelyxError("autodownload_snapshot_unconfirmed")
    return {"presets":{name:download_settings(getattr(response,name)) for name in DOWNLOAD_PRESETS},
            "basis":"native_autodownload_presets"}


async def change_autodownload(client,req,check,authorize):
    before=await autodownload_snapshot(client,check)
    prior=before["presets"][req.preset]
    desired={**prior,**req.value}
    authorize(None)
    if desired==prior:
        return {"preset":req.preset,**prior,"basis":before["basis"],
                "transition":"already_in_requested_state"}
    flags={} if req.preset=="medium" else {req.preset:True}
    check()
    ack=await client(functions.account.SaveAutoDownloadSettingsRequest(types.AutoDownloadSettings(**desired),**flags))
    try:
        check()
        if ack is not True:
            raise TelyxError("autodownload_ack_unconfirmed")
        after=await autodownload_snapshot(client,check)
        expected={**before["presets"],req.preset:desired}
        if after["presets"]!=expected:
            raise TelyxError("autodownload_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise media_readback_error("autodownload_readback_unconfirmed",exc) from None
    return {"preset":req.preset,**desired,"basis":after["basis"],"transition":"requested_state_verified"}
