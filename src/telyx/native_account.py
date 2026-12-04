# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Account-level native reads and explicit profile changes.

Use the enrolled session, never a second session or raw RPC passthrough.
The Core owns authority, actor binding, durable intent and recovery.
"""
from dataclasses import asdict

from telethon import functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .peers import describe_peer, dialog_summary, peer_id


def verify_self(user, actor):
    if (not isinstance(user, types.User) or user.id != actor
            or user.bot or user.deleted or user.min):
        raise TelyxError("account_identity_changed")


async def self_snapshot(client, actor, check_context):
    response = await client(functions.users.GetFullUserRequest(types.InputUserSelf()))
    check_context()
    if (not isinstance(response, types.users.UserFull)
            or not isinstance(response.full_user, types.UserFull)
            or response.full_user.id != actor):
        raise TelyxError("profile_readback_unconfirmed")
    matches = [user for user in response.users if getattr(user, "id", None) == actor]
    if len(matches) != 1:
        raise TelyxError("profile_readback_unconfirmed")
    user = matches[0]
    verify_self(user, actor)
    return user,response.full_user


def status_projection(native):
    value={}
    if isinstance(native,types.UserStatusOnline):
        value.update(status="online",expires=native.expires.isoformat() if native.expires is not None else None)
    elif isinstance(native,types.UserStatusOffline):
        value.update(status="offline",was_online=native.was_online.isoformat() if native.was_online is not None else None)
    elif isinstance(native,(types.UserStatusRecently,types.UserStatusLastWeek,types.UserStatusLastMonth)):
        value.update(status={types.UserStatusRecently:"recently",types.UserStatusLastWeek:"last_week",
                             types.UserStatusLastMonth:"last_month"}[type(native)])
    elif native is None or isinstance(native,types.UserStatusEmpty):
        value.update(status="unknown")
    else:
        value.update(status="unknown",native_type=type(native).__name__)
    return value


async def read_profile(client, actor, check_context):
    user,full=await self_snapshot(client,actor,check_context)
    return {"user_id": actor, "first_name": user.first_name or "",
            "last_name": user.last_name or "", "about": full.about or "",
            "username": user.username, "premium": bool(user.premium),
            "basis": "native_full_user"}


async def update_profile(client, actor, values, check_context, check_authority):
    check_context()
    before = await read_profile(client, actor, check_context)
    check_authority()
    if all(before[key] == value for key, value in values.items()):
        return redact_json({**before, "transition": "already_in_requested_state"})
    acknowledgement = await client(functions.account.UpdateProfileRequest(**values))
    try:
        check_context()
        verify_self(acknowledgement, actor)
        after = await read_profile(client, actor, check_context)
    except Exception as exc:
        raise TelyxError("profile_readback_unavailable", error_type=type(exc).__name__) from None
    if any(after[key] != value for key, value in values.items()):
        raise TelyxError("profile_effect_unconfirmed")
    return redact_json({**after, "transition": "requested_state_verified"})


async def contact_snapshot(client, actor, check_context):
    response = await client(functions.contacts.GetContactsRequest(hash=0))
    check_context()
    if not isinstance(response, types.contacts.Contacts):
        # NotModified without a supplied snapshot is not an empty address book.
        raise TelyxError("contacts_snapshot_unavailable")
    users = {}
    for user in response.users:
        identifier = getattr(user, "id", None)
        users.setdefault(identifier, []).append(user)
    entries, seen, complete = {}, set(), True
    for entry in response.contacts:
        if not isinstance(entry, types.Contact) or entry.user_id in seen:
            complete = False
            continue
        seen.add(entry.user_id)
        matched = users.get(entry.user_id, [])
        if len(matched) != 1 or not isinstance(matched[0], types.User):
            complete = False
            continue
        user = matched[0]
        identity = describe_peer(user, actor_id=actor)
        if identity.representation != "full" or identity.kind not in ("user", "bot", "self"):
            complete = False
            continue
        entries[entry.user_id]=(entry,user,identity)
    return entries, complete


def contact_projection(entry):
    contact,user,identity=entry
    return redact_json({**asdict(dialog_summary(identity,user)), "mutual_contact":bool(contact.mutual),
                        "first_name":user.first_name or "", "last_name":user.last_name or ""})


async def read_contacts(client, actor, check_context):
    entries,complete=await contact_snapshot(client,actor,check_context)
    return {"peers":[contact_projection(entry) for entry in entries.values()],
            "complete":complete,"basis":"native_contacts"}


async def contact_reference(client, actor, marked_id, check_context):
    user=await client.get_entity(marked_id)
    check_context()
    if not isinstance(user,types.User) or peer_id(user)!=marked_id or user.deleted or user.min:
        raise TelyxError("contact_identity_mismatch")
    try:
        return utils.get_input_user(user)
    except (ValueError,TypeError):
        raise TelyxError("contact_reference_unavailable") from None


async def change_contact(client, actor, method, req, subject, check_context, check_authority):
    desired=method=="contact_add"
    check_context()
    before,complete=await contact_snapshot(client,actor,check_context)
    check_authority()
    prior=before.get(req.marked_id)
    def matches(entry):
        if not desired:
            return entry is None
        if entry is None:
            return False
        user=entry[1]
        return (user.first_name or "",user.last_name or "")==(req.first_name,req.last_name)
    def result(entry,transition):
        return {"marked_id":req.marked_id,"is_contact":desired,
                "contact":contact_projection(entry) if entry is not None else None,
                "transition":transition,"basis":"native_contacts"}
    if matches(prior) and (desired or complete):
        return result(prior,"already_in_requested_state")
    request=(functions.contacts.AddContactRequest(subject,req.first_name,req.last_name,phone="",
                 add_phone_privacy_exception=False) if desired
             else functions.contacts.DeleteContactsRequest([subject]))
    await client(request)
    try:
        check_context()
        after,complete=await contact_snapshot(client,actor,check_context)
    except Exception as exc:
        raise TelyxError("contact_readback_unavailable",error_type=type(exc).__name__) from None
    entry=after.get(req.marked_id)
    if not matches(entry) or (not desired and not complete):
        raise TelyxError("contact_effect_unconfirmed")
    return result(entry,"requested_state_verified")
