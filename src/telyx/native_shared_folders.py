# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shareable dialog folders on the existing enrolled actor.

Folder identity, exported capability link, selected membership and migration
are distinct native resources. Never infer one from a display title.
"""
from hashlib import sha256

from telethon import functions,types,utils

from .bot_api import redact,redact_json
from .config import TelyxError
from .message_content import projected_entities,redact_projected_links
from .models import normalize_folder_invite
from .native_chats import exact_basic_chat,migrated_destination
from .native_folders import folder_snapshot,selected_peers
from .native_membership import read_membership
from .peers import peer_id,peer_namespace,describe_peer,dialog_summary


def digest_slug(slug):
    return sha256(slug.encode()).hexdigest()


def invite_slug(invite):
    if not isinstance(invite,types.ExportedChatlistInvite):
        raise TelyxError("shared_folder_invite_unavailable")
    try:
        return normalize_folder_invite(invite.url)
    except (ValueError,TypeError):
        raise TelyxError("shared_folder_invite_identity_unavailable") from None


def marked_refs(refs):
    ids=[peer_id(ref) for ref in refs]
    if len(set(ids))!=len(ids):
        raise TelyxError("shared_folder_peer_identity_mismatch")
    return ids


def invite_projection(invite,*,known_tokens=()):
    slug=invite_slug(invite)
    return {"invite_ref":digest_slug(slug),
            "title":redact(invite.title,known_tokens=(*known_tokens,slug,invite.url)),
            "peer_ids":marked_refs(invite.peers)}


async def exported_invites(client,folder_id,check):
    response=await client(functions.chatlists.GetExportedInvitesRequest(
        types.InputChatlistDialogFilter(folder_id)))
    check()
    if not isinstance(response,types.chatlists.ExportedInvites):
        raise TelyxError("shared_folder_invite_snapshot_unavailable")
    entries={}
    for invite in response.invites:
        projected=invite_projection(invite)
        ref=projected["invite_ref"]
        if ref in entries:
            raise TelyxError("shared_folder_invite_identity_mismatch")
        entries[ref]=invite
    return entries


async def require_folder(client,actor,folder_id,check,*,shared=False):
    entries,_=await folder_snapshot(client,actor,check)
    folder=entries.get(folder_id)
    if folder is None:
        raise TelyxError("folder_not_found")
    if shared and not isinstance(folder,types.DialogFilterChatlist):
        raise TelyxError("shared_folder_required")
    return folder


def entity_inventory(response):
    inventory={}
    for entity in (*response.chats,*response.users):
        mid=peer_id(entity)
        if mid in inventory:
            raise TelyxError("shared_folder_peer_identity_mismatch")
        inventory[mid]=entity
    return inventory


def project_peers(ids,inventory,actor,*,relation):
    rows=[]
    for mid in ids:
        entity=inventory.get(mid)
        if entity is None:
            rows.append({"marked_id":mid,"representation":"reference","relation":relation})
        else:
            identity=describe_peer(entity,actor_id=actor)
            rows.append({**vars(dialog_summary(identity,entity)),"relation":relation})
    return rows


async def preview_invite(client,actor,slug,check):
    response=await client(functions.chatlists.CheckChatlistInviteRequest(slug))
    check()
    if isinstance(response,types.chatlists.ChatlistInvite):
        available=marked_refs(response.peers)
        existing=[]
        folder_id=None
        title={"title":response.title.text,
               "title_entities":projected_entities(response.title.entities,response.title.text)}
    elif isinstance(response,types.chatlists.ChatlistInviteAlready):
        available=marked_refs(response.missing_peers)
        existing=marked_refs(response.already_peers)
        folder_id=response.filter_id
        if folder_id<=0 or set(available)&set(existing):
            raise TelyxError("shared_folder_invite_identity_mismatch")
        title={}
    else:
        raise TelyxError("shared_folder_invite_snapshot_unavailable")
    inventory=entity_inventory(response)
    result={"invite_ref":digest_slug(slug),"folder_id":folder_id,
            "imported":folder_id is not None,
            "peers":[*project_peers(available,inventory,actor,relation="available"),
                     *project_peers(existing,inventory,actor,relation="included")],
            **title,"basis":"native_shared_folder_invite"}
    # Preserve structural keys, native IDs and digest even when the
    # opaque credential is short. Redact only provider display content.
    if "title" in result:
        title=redact(result["title"],known_tokens=(slug,))
        if title!=result["title"]:
            result["title_entities"]=[]
        result["title"]=title
        for entity in result["title_entities"]:
            for field in ("url","language","old_text"):
                if isinstance(entity.get(field),str):
                    entity[field]=redact(entity[field],known_tokens=(slug,))
    for row in result["peers"]:
        for field in ("label","username"):
            if row.get(field) is not None:
                row[field]=redact(row[field],known_tokens=(slug,))
    return redact_json(redact_projected_links(result)),available,existing,inventory


async def pending_updates(client,folder_id,check):
    response=await client(functions.chatlists.GetChatlistUpdatesRequest(
        types.InputChatlistDialogFilter(folder_id)))
    check()
    if not isinstance(response,types.chatlists.ChatlistUpdates):
        raise TelyxError("shared_folder_update_snapshot_unavailable")
    return marked_refs(response.missing_peers),entity_inventory(response)


async def read_shared_folder(client,actor,req,method,check,authorize):
    if method=="folder_invite_inspect":
        result,*_=await preview_invite(client,actor,req.invite_slug,check)
        return result
    folder=await require_folder(client,actor,req.folder_id,check,shared=method!="folder_invites_list")
    if method in ("folder_invites_list","folder_invite_link"):
        entries=(await exported_invites(client,req.folder_id,check)
                 if isinstance(folder,types.DialogFilterChatlist) else {})
        if method=="folder_invites_list":
            credentials=tuple(token for invite in entries.values()
                              for token in (invite_slug(invite),invite.url))
            return {"folder_id":req.folder_id,
                    "invites":[invite_projection(i,known_tokens=credentials) for i in entries.values()],
                    "basis":"native_shared_folder_invites"}
        invite=entries.get(req.invite_ref)
        if invite is None:
            raise TelyxError("shared_folder_invite_not_found")
        for mid in marked_refs(invite.peers):
            authorize(mid)
        # The explicit link read is the sole raw-link response, not a
        # scenario action or durable mutation result.
        return {"folder_id":req.folder_id,"invite_ref":req.invite_ref,
                "peer_ids":marked_refs(invite.peers),"link":invite.url}
    if method=="folder_updates_read":
        ids,inventory=await pending_updates(client,req.folder_id,check)
        return {"folder_id":req.folder_id,"peers":project_peers(ids,inventory,actor,relation="available"),
                "basis":"native_shared_folder_updates"}
    response=await client(functions.chatlists.GetLeaveChatlistSuggestionsRequest(
        types.InputChatlistDialogFilter(req.folder_id)))
    check()
    if not isinstance(response,list):
        raise TelyxError("shared_folder_leave_suggestions_unavailable")
    ids=marked_refs(response)
    if not set(ids)<=selected_peers(folder,actor):
        raise TelyxError("shared_folder_leave_suggestions_identity_mismatch")
    return {"folder_id":req.folder_id,"peers":[{"marked_id":mid} for mid in ids],
            "basis":"native_shared_folder_leave_suggestions"}


async def selected_inputs(client,ids,inventory,actor,check,authorize):
    refs=[]
    for mid in ids:
        authorize(mid)
        entity=inventory.get(mid)
        if entity is None:
            entity=await client.get_entity(mid)
            check()
        if peer_id(entity)!=mid:
            raise TelyxError("shared_folder_peer_identity_mismatch")
        identity=describe_peer(entity,actor_id=actor)
        if identity.representation!="full" or identity.kind not in ("basic_group","supergroup","gigagroup","broadcast"):
            raise TelyxError("shared_folder_peer_unavailable")
        try:
            ref=utils.get_input_peer(entity)
        except (ValueError,TypeError):
            raise TelyxError("shared_folder_peer_reference_unavailable") from None
        if peer_id(ref)!=mid:
            raise TelyxError("shared_folder_peer_identity_mismatch")
        refs.append(ref)
    return refs


async def verify_membership(client,ids,actor,check,expected,inventory=None):
    inventory=inventory or {}
    for mid in ids:
        entity=inventory.get(mid)
        if entity is None:
            entity=await client.get_entity(mid)
            check()
        if peer_id(entity)!=mid:
            raise TelyxError("shared_folder_peer_identity_mismatch")
        state=await read_membership(client,entity,actor)
        check()
        if state.is_member is not expected:
            raise TelyxError("shared_folder_membership_unconfirmed")


async def migration_selection(client,ids,actor,check,progress,affected):
    actual=[]
    migrations=[]
    candidates=[]
    for mid in ids:
        if peer_namespace(mid)=="chat":
            # Read the original basic-chat namespace directly. An entity
            # cache/resolve may already redirect the old selector.
            source=await exact_basic_chat(client,utils.resolve_id(mid)[0],check)
            if peer_id(source)!=mid:
                raise TelyxError("shared_folder_migration_identity_unconfirmed")
            if not isinstance(source.migrated_to,types.InputChannel):
                raise TelyxError("shared_folder_migration_identity_unconfirmed")
            candidates.append({"source_marked_id":mid,"destination_marked_id":peer_id(source.migrated_to)})
            progress({"stage":"shared_folder_migration_observed","affected_peer_ids":sorted(affected),
                      "migration_candidates":candidates,"migrations":migrations})
            migration=await migrated_destination(client,source,actor,check)
            actual.append(migration["destination_marked_id"])
            migrations.append(migration)
            progress({"stage":"shared_folder_migration_verified","affected_peer_ids":sorted(affected),
                      "migration_candidates":candidates,"migrations":migrations})
        else:
            actual.append(mid)
    if len(set(actual))!=len(actual):
        raise TelyxError("shared_folder_migration_identity_unconfirmed")
    return actual,migrations


def uncertain(exc):
    return TelyxError("shared_folder_readback_unconfirmed",error_type=type(exc).__name__,
                      reason=exc.details["kind"] if isinstance(exc,TelyxError) else "native_readback_failed")


async def change_exported(client,actor,req,method,check,authorize,progress):
    folder=await require_folder(client,actor,req.folder_id,check,shared=method!="folder_invite_export")
    chatlist=types.InputChatlistDialogFilter(req.folder_id)
    before=await exported_invites(client,req.folder_id,check) if isinstance(folder,types.DialogFilterChatlist) else {}
    existing=before.get(getattr(req,"invite_ref",None))
    affected=set()
    if existing is not None:
        affected.update(marked_refs(existing.peers))
    selected=getattr(req,"peer_ids",None)
    if selected is not None:
        affected.update(selected)
    if method=="folder_invite_export" and not isinstance(folder,types.DialogFilterChatlist):
        # Export converts the filter itself. Use the existing configured
        # grant for all of its explicit old peer references as well.
        affected.update(selected_peers(folder,actor))
    for mid in affected:
        authorize(mid)
    if method=="folder_invite_delete" and existing is None:
        return {"folder_id":req.folder_id,"invite_ref":req.invite_ref,"deleted":True,
                "affected_peer_ids":sorted(affected),"transition":"already_in_requested_state"}
    if method=="folder_invite_edit" and existing is None:
        raise TelyxError("shared_folder_invite_not_found")
    if method=="folder_invite_delete":
        request=functions.chatlists.DeleteExportedInviteRequest(chatlist,invite_slug(existing))
    else:
        desired=selected if selected is not None else marked_refs(existing.peers)
        title=req.title if req.title is not None else existing.title
        if existing is not None and desired==marked_refs(existing.peers) and title==existing.title:
            return {"folder_id":req.folder_id,"invite":invite_projection(existing),
                    "affected_peer_ids":sorted(affected),"transition":"already_in_requested_state"}
        refs=await selected_inputs(client,desired,{},actor,check,authorize) if selected is not None else None
        if method=="folder_invite_export":
            request=functions.chatlists.ExportChatlistInviteRequest(chatlist,title,refs)
        else:
            request=functions.chatlists.EditExportedInviteRequest(chatlist,invite_slug(existing),
                                                                   title=req.title,peers=refs)
    authorize(None)
    for mid in affected:
        authorize(mid)
    check()
    evidence={"stage":"shared_folder_invite_intent","affected_peer_ids":sorted(affected)}
    progress(evidence)
    response=await client(request)
    try:
        check()
        if method=="folder_invite_delete":
            if response is not True:
                raise TelyxError("shared_folder_invite_acknowledgement_unconfirmed")
            after=await exported_invites(client,req.folder_id,check)
            if req.invite_ref in after:
                raise TelyxError("shared_folder_invite_effect_unconfirmed")
            return {"folder_id":req.folder_id,"invite_ref":req.invite_ref,"deleted":True,
                    "affected_peer_ids":sorted(affected),"transition":"requested_state_verified"}
        if method=="folder_invite_export":
            if (not isinstance(response,types.chatlists.ExportedChatlistInvite)
                    or not isinstance(response.filter,types.DialogFilterChatlist)
                    or response.filter.id!=req.folder_id):
                raise TelyxError("shared_folder_invite_acknowledgement_unconfirmed")
            ack=response.invite
        else:
            ack=response
        ref=digest_slug(invite_slug(ack))
        if (method=="folder_invite_export" and ref in before) or (existing is not None and ref!=req.invite_ref):
            raise TelyxError("shared_folder_invite_identity_mismatch")
        evidence.update(stage="shared_folder_invite_acknowledged",invite_ref=ref)
        progress(evidence)
        # Native export can convert selected basic groups; verify the old
        # chat's reciprocal migration pointer, not a title or guessed ID.
        expected,migrations=await migration_selection(client,desired,actor,check,
            lambda value:progress({**evidence,**value}),affected)
        if ack.title!=title or set(marked_refs(ack.peers))!=set(expected):
            raise TelyxError("shared_folder_invite_effect_unconfirmed")
        observed=await require_folder(client,actor,req.folder_id,check,shared=True)
        if not set(expected)<=selected_peers(observed,actor):
            raise TelyxError("shared_folder_invite_effect_unconfirmed")
        after=await exported_invites(client,req.folder_id,check)
        actual=after.get(ref)
        if actual is None or actual.title!=title or set(marked_refs(actual.peers))!=set(expected):
            raise TelyxError("shared_folder_invite_effect_unconfirmed")
        for mid in affected:
            authorize(mid)
        credentials=tuple(token for invite in after.values() for token in (invite_slug(invite),invite.url))
        return {"folder_id":req.folder_id,"invite":invite_projection(actual,known_tokens=credentials),"migrations":migrations,
                "affected_peer_ids":sorted(affected),"transition":"requested_state_verified"}
    except Exception as exc:
        raise uncertain(exc) from None


async def change_imported(client,actor,req,method,check,authorize,progress):
    selected=req.peer_ids if hasattr(req,"peer_ids") else []
    affected=set(selected)
    inventory={}
    if method=="folder_invite_join":
        preview,available,existing,inventory=await preview_invite(client,actor,req.invite_slug,check)
        folder_id=preview["folder_id"]
        if not set(selected)<=set(available)|set(existing):
            raise TelyxError("shared_folder_peer_not_in_invite")
        to_join=[mid for mid in selected if mid not in existing]
        refs=await selected_inputs(client,to_join,inventory,actor,check,authorize)
        request=functions.chatlists.JoinChatlistInviteRequest(req.invite_slug,refs)
        noop=folder_id is not None and not to_join
    else:
        folder_id=req.folder_id
        folder=await require_folder(client,actor,folder_id,check,shared=True)
        chatlist=types.InputChatlistDialogFilter(folder_id)
        if method=="folder_leave":
            affected.update(selected_peers(folder,actor))
            if not set(selected)<=selected_peers(folder,actor):
                raise TelyxError("shared_folder_peer_not_in_folder")
            request=functions.chatlists.LeaveChatlistRequest(chatlist,
                await selected_inputs(client,selected,{},actor,check,authorize))
            noop=False
        else:
            available,inventory=await pending_updates(client,folder_id,check)
            if method=="folder_updates_hide":
                # Hiding affects all pending suggestions, not memberships.
                affected.update(available)
                request=functions.chatlists.HideChatlistUpdatesRequest(chatlist)
                noop=not available
            else:
                if not set(selected)<=set(available):
                    raise TelyxError("shared_folder_peer_not_in_updates")
                request=functions.chatlists.JoinChatlistUpdatesRequest(chatlist,
                    await selected_inputs(client,selected,inventory,actor,check,authorize))
                noop=False
    authorize(None)
    for mid in affected:
        authorize(mid)
    check()
    evidence={"stage":"shared_folder_effect_intent","folder_id":folder_id,
              "affected_peer_ids":sorted(affected)}
    progress(evidence)
    if not noop:
        response=await client(request)
        # Bool for hide; native Updates for join and leave. Readback below
        # remains authoritative even if provider acknowledgement differs.
        if method=="folder_updates_hide" and response is not True:
            raise TelyxError("shared_folder_acknowledgement_unconfirmed")
    try:
        check()
        if method=="folder_invite_join":
            after,_,included,inventory=await preview_invite(client,actor,req.invite_slug,check)
            if after["folder_id"] is None or (folder_id is not None and after["folder_id"]!=folder_id):
                raise TelyxError("shared_folder_import_identity_unconfirmed")
            folder_id=after["folder_id"]
            progress({**evidence,"stage":"shared_folder_import_acknowledged","folder_id":folder_id})
            if not set(selected)<=set(included):
                raise TelyxError("shared_folder_import_effect_unconfirmed")
        if method=="folder_leave":
            entries,_=await folder_snapshot(client,actor,check)
            if folder_id in entries:
                raise TelyxError("shared_folder_leave_effect_unconfirmed")
            await verify_membership(client,selected,actor,check,False)
            result={"deleted":True,"left_peer_ids":selected}
        elif method=="folder_updates_hide":
            remaining,_=await pending_updates(client,folder_id,check)
            if remaining:
                raise TelyxError("shared_folder_updates_hide_unconfirmed")
            result={"pending_peer_ids":[]}
        else:
            folder=await require_folder(client,actor,folder_id,check,shared=True)
            if not set(selected)<=selected_peers(folder,actor):
                raise TelyxError("shared_folder_import_effect_unconfirmed")
            await verify_membership(client,selected,actor,check,True,inventory)
            result={"joined_peer_ids":selected}
        for mid in affected:
            authorize(mid)
    except Exception as exc:
        raise uncertain(exc) from None
    return {"folder_id":folder_id,**result,"affected_peer_ids":sorted(affected),
            "basis":"native_shared_folder","transition":"already_in_requested_state" if noop else "requested_state_verified"}


EXPORT_MUTATIONS={"folder_invite_export","folder_invite_edit","folder_invite_delete"}
IMPORT_MUTATIONS={"folder_invite_join","folder_updates_join","folder_updates_hide","folder_leave"}
SHARED_MUTATIONS=EXPORT_MUTATIONS|IMPORT_MUTATIONS
SHARED_READS={"folder_invites_list","folder_invite_link","folder_invite_inspect",
              "folder_updates_read","folder_leave_suggestions"}


async def change_shared_folder(client,actor,req,method,check,authorize,progress):
    if method in EXPORT_MUTATIONS:
        return await change_exported(client,actor,req,method,check,authorize,progress)
    if method in IMPORT_MUTATIONS:
        return await change_imported(client,actor,req,method,check,authorize,progress)
    raise TelyxError("unknown_shared_folder_action")
