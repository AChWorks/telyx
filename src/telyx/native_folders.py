# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native account-owned custom dialog folders; separate from the archive."""
from copy import copy

from telethon import functions, types, utils

from .bot_api import redact_json
from .config import TelyxError
from .message_content import native_entities, projected_entities, validate_text_spans, redact_projected_links
from .peers import peer_id

PEER_LISTS={"pinned_peer_ids":"pinned_peers","include_peer_ids":"include_peers",
            "exclude_peer_ids":"exclude_peers"}
RULES=("contacts","non_contacts","groups","broadcasts","bots",
       "exclude_muted","exclude_read","exclude_archived")
SETTINGS=("title_noanimate","emoticon","color")


def input_id(peer,actor):
    return actor if isinstance(peer,types.InputPeerSelf) else peer_id(peer)


def folder_id(folder):
    if isinstance(folder,types.DialogFilterDefault):
        return 0
    if isinstance(folder,(types.DialogFilter,types.DialogFilterChatlist)):
        return folder.id
    raise TelyxError("folder_representation_unavailable")


def project_folder(folder,actor):
    identifier=folder_id(folder)
    if identifier==0:
        return {"folder_id":0,"kind":"default"}
    result={"folder_id":identifier,
            "kind":"custom" if isinstance(folder,types.DialogFilter) else "shared",
            "title":folder.title.text,"title_entities":projected_entities(folder.title.entities,folder.title.text)}
    for name,field in PEER_LISTS.items():
        if hasattr(folder,field):
            result[name]=[input_id(item,actor) for item in getattr(folder,field)]
    for name in RULES:
        if hasattr(folder,name):
            result[name]=bool(getattr(folder,name))
    for name in SETTINGS:
        value=getattr(folder,name)
        result[name]=bool(value) if name=="title_noanimate" else value or None if name=="emoticon" else value
    if isinstance(folder,types.DialogFilterChatlist):
        result["has_my_invites"]=bool(folder.has_my_invites)
    return result


async def folder_snapshot(client,actor,check):
    response=await client(functions.messages.GetDialogFiltersRequest())
    check()
    if not isinstance(response,types.messages.DialogFilters):
        raise TelyxError("folder_snapshot_unavailable")
    entries={}
    for item in response.filters:
        identifier=folder_id(item)
        if identifier in entries or identifier<0 or (identifier==0 and not isinstance(item,types.DialogFilterDefault)):
            raise TelyxError("folder_snapshot_identity_mismatch")
        entries[identifier]=item
    return entries,bool(response.tags_enabled)


def visible_folders(result,authorize):
    for folder in result.get("folders",[]):
        for name in PEER_LISTS:
            if name not in folder:
                continue
            visible=[]
            for identifier in folder[name]:
                try:
                    authorize(identifier)
                except TelyxError as exc:
                    if exc.details["kind"]!="authority_peer_denied":
                        raise
                else:
                    visible.append(identifier)
            if len(visible)!=len(folder[name]):
                folder["peer_selection_partial"]=True
            folder[name]=visible
    return result


async def list_folders(client,actor,check):
    entries,tags=await folder_snapshot(client,actor,check)
    return redact_json(redact_projected_links({"folders":[project_folder(folder,actor) for folder in entries.values()],
                        "tags_enabled":tags,"basis":"native_dialog_filters"}))


def selected_peers(folder,actor):
    return {input_id(peer,actor) for field in PEER_LISTS.values()
            for peer in getattr(folder,field,[])}


async def resolve_inputs(client,ids,actor,check,authorize):
    result=[]
    for identifier in ids:
        authorize(identifier)
        if identifier==actor:
            result.append(types.InputPeerSelf())
            continue
        entity=await client.get_entity(identifier)
        check()
        if peer_id(entity)!=identifier:
            raise TelyxError("folder_peer_identity_mismatch")
        try:
            input_peer=utils.get_input_peer(entity)
        except (TypeError,ValueError):
            raise TelyxError("folder_peer_reference_unavailable") from None
        if input_id(input_peer,actor)!=identifier:
            raise TelyxError("folder_peer_identity_mismatch")
        result.append(input_peer)
    return result


async def change_folder(client,actor,req,method,check,authorize,progress=None):
    entries,tags=await folder_snapshot(client,actor,check)
    authorize(None)
    affected=set()
    if method=="folder_tags_set":
        expected=req.enabled
        native=functions.messages.ToggleDialogFilterTagsRequest(expected)
        before=tags
        def matches(current,current_tags):
            return current_tags==expected
        def outcome(current,current_tags):
            return {"tags_enabled":current_tags}
    elif method=="folder_order":
        expected=req.folder_ids
        native=functions.messages.UpdateDialogFiltersOrderRequest(expected)
        before=list(entries)
        def matches(current,current_tags):
            return list(current)==expected
        def outcome(current,current_tags):
            return {"folder_ids":list(current)}
    else:
        identifier=req.folder_id
        old=entries.get(identifier)
        if method=="folder_delete":
            if old is not None:
                affected=selected_peers(old,actor)
                for marked in affected:
                    authorize(marked)
            native=functions.messages.UpdateDialogFilterRequest(identifier)
            expected=None
            before=project_folder(old,actor) if old is not None else None
            def matches(current,current_tags):
                return identifier not in current
            def outcome(current,current_tags):
                return {"folder_id":identifier,"deleted":True}
        else:
            if old is None:
                if req.title is None:
                    raise TelyxError("folder_title_required")
                draft=types.DialogFilter(identifier,types.TextWithEntities(req.title,[]),[],[],[])
            else:
                draft=copy(old)
            if req.title is not None or req.title_entities is not None:
                text=req.title if req.title is not None else draft.title.text
                if req.title_entities is not None:
                    validate_text_spans(text,req.title_entities)
                    entities=native_entities(req.title_entities)
                elif text==draft.title.text:
                    entities=draft.title.entities
                else:
                    entities=[]
                draft.title=types.TextWithEntities(text,entities or [])
            for name in (*RULES,*SETTINGS):
                value=getattr(req,name)
                if value is not None:
                    if not hasattr(draft,name):
                        raise TelyxError("folder_setting_not_supported_for_kind",field=name)
                    setattr(draft,name,value)
            for name,field in PEER_LISTS.items():
                value=getattr(req,name)
                if value is None:
                    continue
                if not hasattr(draft,field):
                    raise TelyxError("folder_setting_not_supported_for_kind",field=name)
                previous=[input_id(p,actor) for p in getattr(draft,field)]
                # Only explicitly selected and actually removed peers are
                # affected; omitted lists retain their native references.
                affected.update(value)
                affected.update(set(previous)-set(value))
                for marked in affected:
                    authorize(marked)
                setattr(draft,field,await resolve_inputs(client,value,actor,check,authorize))
            expected=project_folder(draft,actor)
            before=project_folder(old,actor) if old is not None else None
            native=functions.messages.UpdateDialogFilterRequest(identifier,draft)
            def matches(current,current_tags):
                actual=current.get(identifier)
                return actual is not None and project_folder(actual,actor)==expected
            def outcome(current,current_tags):
                return {"folder_id":identifier,"folders":[project_folder(current[identifier],actor)]}
    if before==expected:
        result=outcome(entries,tags)
        transition="already_in_requested_state"
    else:
        authorize(None)
        for marked in affected:
            authorize(marked)
        if progress is not None:
            progress({"stage":"folder_effect_intent","affected_peer_ids":sorted(affected)})
        check()
        await client(native)
        try:
            check()
            current,current_tags=await folder_snapshot(client,actor,check)
            if not matches(current,current_tags):
                raise TelyxError("folder_effect_unconfirmed")
            result=outcome(current,current_tags)
            transition="requested_state_verified"
        except Exception as exc:
            raise TelyxError("folder_readback_unconfirmed",error_type=type(exc).__name__,
                             reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed") from None
    return redact_json(redact_projected_links(visible_folders({**result,"affected_peer_ids":sorted(affected),
                                      "transition":transition},authorize)))
