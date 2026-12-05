# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared native editable/collectible username inventory and verified mutations."""
from telethon import errors,types
from .config import TelyxError
from .diagnostic import native_readback_error


def username_inventory(user):
    if user.usernames is None:
        rows=[{"username":user.username,"active":True,"editable":True}] if user.username else []
    else:
        rows=[]
        for entry in user.usernames:
            if not isinstance(entry,types.Username) or not entry.username:
                raise TelyxError("username_snapshot_unavailable")
            rows.append({"username":entry.username,"active":bool(entry.active),"editable":bool(entry.editable)})
        if user.username and not any(row["username"].casefold()==user.username.casefold() for row in rows):
            raise TelyxError("username_snapshot_inconsistent")
    if len({row["username"].casefold() for row in rows})!=len(rows) or sum(row["editable"] for row in rows)>1:
        raise TelyxError("username_snapshot_inconsistent")
    active=[row["username"] for row in rows if row["active"]]
    return {"editable_username":next((row["username"] for row in rows if row["editable"]),None),
            "primary_username":active[0] if active else None,"active_usernames":active,
            "usernames":rows}

async def check_name(client,req,check,native):
    try:
        available=await client(native)
    except (errors.UsernameInvalidError,errors.UsernameOccupiedError,errors.UsernamePurchaseAvailableError) as exc:
        check()
        state={errors.UsernameInvalidError:"invalid",errors.UsernameOccupiedError:"occupied",
               errors.UsernamePurchaseAvailableError:"purchase_available"}[type(exc)]
        return {"username":req.username,"available":False,"state":state,"basis":"native_username_check"}
    check()
    if type(available) is not bool:
        raise TelyxError("username_check_unavailable")
    return {"username":req.username,"available":available,
            "state":"available" if available else "unavailable","basis":"native_username_check"}


def collectible_state(snapshot):
    return {row["username"].casefold():row["active"] for row in snapshot["usernames"] if not row["editable"]}


async def change_name(client,req,action,check,authorize,read,namespace,prefix=(),verify_ack=None):
    before=await read()
    names={row["username"].casefold():row for row in before["usernames"]}
    collect=collectible_state(before)
    if action=="set":
        requested=req.username.casefold()
        def matches(observed):
            return ((observed["editable_username"] or "").casefold()==requested
                    and collectible_state(observed)==collect)
        native=namespace.UpdateUsernameRequest(*prefix,req.username)
    elif action=="toggle":
        key=req.username.casefold()
        if key not in collect:
            raise TelyxError("collectible_username_not_associated")
        expected={**collect,key:req.active}
        def matches(observed):
            return (collectible_state(observed)==expected and
                    observed["editable_username"]==before["editable_username"])
        native=namespace.ToggleUsernameRequest(*prefix,names[key]["username"],req.active)
    else:
        desired=[name.casefold() for name in req.order]
        if set(desired)!={name.casefold() for name in before["active_usernames"]}:
            raise TelyxError("username_order_requires_active_inventory")
        def matches(observed):
            return ([name.casefold() for name in observed["active_usernames"]]==desired and
                    collectible_state(observed)==collect and
                    observed["editable_username"]==before["editable_username"])
        native=namespace.ReorderUsernamesRequest(*prefix,[names[key]["username"] for key in desired])
    authorize(None)
    if matches(before):
        return {**before,"transition":"already_in_requested_state"}
    check()
    try:
        ack=await client(native)
    except errors.UsernameNotModifiedError:
        ack=None
    try:
        check()
        if verify_ack is not None and ack is not None:
            verify_ack(ack)
        after=await read()
        if not matches(after):
            raise TelyxError("username_effect_unconfirmed")
        authorize(None)
    except Exception as exc:
        raise native_readback_error("username_readback_unconfirmed",exc) from None
    return {**after,"transition":"requested_state_verified"}


