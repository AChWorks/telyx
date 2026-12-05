# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native peer identity, separate from actor, alias and membership.

The marked integer is the existing Telegram namespace key. Its sign does
not distinguish a bot from a human. Only the actual native entity supplies
that evidence. Never project access hashes or assume availability from a
peer reference.
"""
from dataclasses import dataclass, asdict
from typing import Literal

from telethon import functions, types, utils

from .config import TelyxError
from .bot_api import redact


PeerKind = Literal["user", "bot", "self", "basic_group", "supergroup",
                   "gigagroup", "broadcast", "monoforum", "community", "unknown"]
Representation = Literal["full", "minimal", "forbidden", "empty", "deleted", "reference"]


@dataclass(frozen=True)
class NativePeer:
    marked_id: int
    namespace: Literal["user", "chat", "channel"]
    kind: PeerKind
    representation: Representation
    forum: bool = False


@dataclass(frozen=True)
class NativeDialog(NativePeer):
    label: str | None = None
    username: str | None = None


def dialog_summary(identity, entity):
    # A display-only label, not identity, authority or an input selector.
    # Do not include phone numbers, access hashes or native session data.
    label = getattr(entity, "title", None)
    if not label and isinstance(entity, types.User):
        label = " ".join(name for name in (entity.first_name, entity.last_name) if name)
    return NativeDialog(**asdict(identity), label=redact(label) if label else None,
                        username=getattr(entity, "username", None))


@dataclass(frozen=True)
class ResolvedNativePeer:
    identity: NativePeer
    primary_username: str | None
    active_usernames: tuple[str, ...]


# Accept native entity and peer references, not arbitrary objects with an
# id attribute (e.g. a message, media or participant from another namespace).
_USERS = (types.User, types.UserEmpty, types.PeerUser, types.InputPeerUser,
          types.InputPeerUserFromMessage, types.InputUser, types.InputUserFromMessage)
_CHATS = (types.Chat, types.ChatEmpty, types.ChatForbidden, types.PeerChat, types.InputPeerChat)
_COMMUNITIES = (types.Community, types.CommunityForbidden)
_CHANNELS = (types.Channel, types.ChannelForbidden, types.PeerChannel, types.InputPeerChannel,
             types.InputPeerChannelFromMessage, types.InputChannel, types.InputChannelFromMessage,
             *_COMMUNITIES)


def peer_namespace(marked_id):
    if type(marked_id) is not int or marked_id == 0:
        raise TelyxError("native_peer_identity_invalid")
    raw_id, kind = utils.resolve_id(marked_id)
    if raw_id <= 0:
        raise TelyxError("native_peer_identity_invalid")
    return {types.PeerUser:"user", types.PeerChat:"chat", types.PeerChannel:"channel"}[kind]


def peer_id(entity):
    if isinstance(entity, _USERS):
        namespace, field = "user", "user_id"
    elif isinstance(entity, _CHATS):
        namespace, field = "chat", "chat_id"
    elif isinstance(entity, _CHANNELS):
        namespace, field = "channel", "channel_id"
    else:
        raise TelyxError("native_peer_identity_required")
    raw = getattr(entity, "id", None)
    if raw is None:
        raw = getattr(entity, field, None)
    if type(raw) is not int or raw <= 0:
        raise TelyxError("native_peer_identity_invalid")
    try:
        # Let the installed native library encode the namespace; verify the
        # round trip rather than imposing a guessed provider ID-length cap.
        marked = utils.get_peer_id(entity)
    except (ValueError, TypeError) as exc:
        raise TelyxError("native_peer_identity_invalid", error_type=type(exc).__name__) from None
    if peer_namespace(marked) != namespace or utils.resolve_id(marked)[0] != raw:
        raise TelyxError("native_peer_identity_invalid")
    return marked


def forward_metadata(header):
    """Project actual native origin evidence, not a guessed sender."""
    if not isinstance(header, types.MessageFwdHeader):
        return None
    result = {"origin": ("peer" if header.from_id is not None else
                         "hidden" if header.from_name is not None else "unspecified")}
    for name in ("from_id", "saved_from_peer", "saved_from_id"):
        value = getattr(header, name, None)
        if value is not None:
            result[name] = peer_id(value)
    for name in ("from_name", "channel_post", "post_author", "saved_from_msg_id",
                 "saved_from_name", "imported", "saved_out", "psa_type"):
        value = getattr(header, name, None)
        if value is not None:
            result[name] = value
    for name in ("date", "saved_date"):
        value = getattr(header, name, None)
        if value is not None:
            result[name] = value.isoformat()
    return result


def describe_peer(entity, *, actor_id=None):
    marked = peer_id(entity)
    namespace = peer_namespace(marked)
    kind, representation, forum = "unknown", "reference", False
    if isinstance(entity, types.User):
        representation = "deleted" if entity.deleted else "minimal" if entity.min else "full"
        if actor_id is not None and entity.is_self and actor_id != marked:
            raise TelyxError("native_peer_actor_mismatch")
        if actor_id == marked:
            # Only the caller's verified account binding establishes self.
            if entity.bot:
                raise TelyxError("native_peer_actor_mismatch")
            kind = "self"
        elif entity.bot:
            kind = "bot"
        elif representation == "full":
            kind = "user"
    elif isinstance(entity, types.UserEmpty):
        representation = "empty"
    elif isinstance(entity, _CHATS):
        kind = "basic_group"
        if isinstance(entity, types.Chat):
            representation = "full"
        elif isinstance(entity, types.ChatForbidden):
            representation = "forbidden"
        elif isinstance(entity, types.ChatEmpty):
            representation = "empty"
    elif isinstance(entity, _COMMUNITIES):
        kind = "community"
        representation = ("forbidden" if isinstance(entity, types.CommunityForbidden)
                          else "minimal" if entity.min else "full")
    elif isinstance(entity, (types.Channel, types.ChannelForbidden)):
        representation = ("forbidden" if isinstance(entity, types.ChannelForbidden)
                          else "minimal" if entity.min else "full")
        if entity.monoforum:
            kind = "monoforum"
        elif getattr(entity, "gigagroup", False):
            kind = "gigagroup"
        elif entity.megagroup:
            kind = "supergroup"
        elif entity.broadcast:
            kind = "broadcast"
        forum = bool(getattr(entity, "forum", False))
    return NativePeer(marked, namespace, kind, representation, forum)


# Telegram's documented per-request pagination window (also used by
# Telethon's dialog iterator); this is not a total discovery limit.
_DIALOG_PAGE_SIZE = 100


def _dialog_reference(dialog):
    if isinstance(dialog, types.DialogCommunity):
        return types.PeerChannel(dialog.community_id)
    if isinstance(dialog, (types.Dialog, types.DialogFolder)):
        return dialog.peer
    raise TelyxError("native_dialog_response_unsupported")


def _dialog_identity(dialog, reference, entity, actor_id):
    community = isinstance(dialog, types.DialogCommunity)
    if entity is None:
        raise TelyxError("native_dialog_pagination_incomplete",
                         reason="missing_native_entity", peer_id=peer_id(reference))
    identity = describe_peer(entity, actor_id=actor_id)
    if identity.marked_id != peer_id(reference) or community != (identity.kind == "community"):
        raise TelyxError("native_dialog_identity_mismatch")
    return dialog_summary(identity, entity)


async def iter_dialog_identities(client, actor_id, *, limit=None, folder=None, check_context=None):
    """Read typed GetDialogs pages on the existing session owner.

    Telethon 1.45's convenience iterator assumes every Dialog has peer,
    top_message and pts. DialogCommunity has none of those. Project native
    rows directly; use a genuine message/peer pair as a continuation, never
    invent a message or offset for a Community. The caller owns authorization.
    """
    if type(actor_id) is not int or actor_id <= 0:
        raise TelyxError("verified_account_required")
    if limit is not None and (type(limit) is not int or limit < 0):
        raise TelyxError("native_dialog_limit_invalid")
    if limit == 0:
        return
    seen = {}
    seen_rows = set()
    cursors = set()
    offset_date, offset_id, offset_peer = None, 0, types.InputPeerEmpty()
    exclude_pinned = False
    while True:
        if check_context is not None:
            check_context()
        page_size = _DIALOG_PAGE_SIZE if limit is None else min(_DIALOG_PAGE_SIZE, limit - len(seen))
        page = await client(functions.messages.GetDialogsRequest(
            offset_date=offset_date, offset_id=offset_id, offset_peer=offset_peer,
            limit=page_size, hash=0, exclude_pinned=exclude_pinned, folder_id=folder))
        if check_context is not None:
            check_context()
        if not isinstance(page, (types.messages.Dialogs, types.messages.DialogsSlice)):
            raise TelyxError("native_dialog_response_unsupported")
        # Normal native calls already process entities in the SDK session.
        # Do not mutate private SDK update cursors or expose access hashes.
        entities = {}
        for entity in (*page.users, *page.chats):
            marked = peer_id(entity)
            previous = entities.get(marked)
            if previous is not None and type(previous) is not type(entity):
                raise TelyxError("native_dialog_identity_mismatch")
            entities[marked] = entity
        dates = {(peer_id(m.peer_id), m.id): m.date for m in page.messages
                 if isinstance(m, (types.Message, types.MessageService))
                 and m.peer_id is not None and m.date is not None}
        anchor = None
        for dialog in page.dialogs:
            reference = _dialog_reference(dialog)
            marked = peer_id(reference)
            entity = entities.get(marked)
            is_folder = isinstance(dialog, types.DialogFolder)
            if is_folder:
                # Folder aggregates are not independent peers.
                seen_rows.add(("folder", dialog.folder.id))
            else:
                identity = _dialog_identity(dialog, reference, entity, actor_id)
                seen_rows.add(("peer", marked))
                if marked in seen:
                    if ((seen[marked] == "community") != (identity.kind == "community")):
                        raise TelyxError("native_dialog_identity_mismatch")
                else:
                    seen[marked] = identity.kind
                    if check_context is not None:
                        check_context()
                    yield identity
                    if limit is not None and len(seen) >= limit:
                        return
            # A Community has no top_message. A pinned row is not an
            # ordering anchor. A folder's top peer may be a real anchor.
            if isinstance(dialog, (types.Dialog, types.DialogFolder)) and not dialog.pinned:
                date = dates.get((marked, dialog.top_message))
                if date is not None and dialog.top_message > 0 and entity is not None:
                    try:
                        input_peer = utils.get_input_peer(entity)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(input_peer, types.InputPeerEmpty):
                        anchor = (date, dialog.top_message, input_peer, marked)
        if isinstance(page, types.messages.Dialogs) or page.count <= len(seen_rows):
            return
        if anchor is None:
            # The first window may be entirely pinned. Retry once with
            # native pin exclusion at the same initial offset.
            if not exclude_pinned and page.dialogs and all(d.pinned for d in page.dialogs):
                exclude_pinned = True
                continue
            raise TelyxError("native_dialog_pagination_incomplete",
                             reason="missing_native_anchor", observed=len(seen))
        date, mid, input_peer, marked = anchor
        cursor = (date, mid, marked)
        if cursor in cursors:
            raise TelyxError("native_dialog_pagination_incomplete",
                             reason="repeated_native_anchor", observed=len(seen))
        cursors.add(cursor)
        offset_date, offset_id, offset_peer = date, mid, input_peer
        exclude_pinned = True


def identity_peer(identity):
    return identity.get("peer_id",identity.get("bot_id"))


def peer_fields(marked_id, kind=None):
    # Legacy positive target bindings were exclusively verified bots. New
    # human/self bindings carry an explicit kind; never infer bot from sign
    # when a verified non-bot kind is available. Preserve old result shapes.
    if marked_id is None or (marked_id > 0 and kind not in ("user", "self")):
        return {"bot_id":marked_id}
    result = {"peer_id":marked_id,"peer_namespace":peer_namespace(marked_id)}
    if kind in ("user", "self"):
        result["peer_kind"] = kind
    return result


def matches_context(config, entity, actor_id=None):
    if config.kind in ("user", "self"):
        native = describe_peer(entity, actor_id=actor_id)
        return native.kind == config.kind and native.marked_id == config.peer_id
    if config.kind in ("community", "monoforum"):
        native = describe_peer(entity, actor_id=actor_id)
        return native.kind == config.kind and native.marked_id == config.peer_id
    if config.kind == "group":
        valid = isinstance(entity,types.Chat) or (isinstance(entity,types.Channel) and
                describe_peer(entity,actor_id=actor_id).kind in ("supergroup","gigagroup"))
    else:
        valid = isinstance(entity,types.Channel) and bool(entity.broadcast)
    return valid and peer_id(entity) == config.peer_id


def sent_by_actor(message, user_id, chat_id):
    # Only used for the native acknowledgement of a request just sent by
    # this client. A channel/anonymous-admin sender may be the chat itself.
    return bool(message.out) and message.sender_id in (None,user_id,chat_id if chat_id < 0 else user_id)


def owned_outgoing(message, user_id, chat_id, recorded_send=False):
    if not message.out:
        return False
    if chat_id > 0:
        return message.sender_id in (None,user_id)
    return (message.sender_id == user_id or
            recorded_send and message.sender_id in (None,chat_id))
