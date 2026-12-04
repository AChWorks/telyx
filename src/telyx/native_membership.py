# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Typed native membership and invite operations.

Callers establish the verified account/session, peer authority and durable
operation identity. Results contain no access hashes or private invite secret.
"""
from dataclasses import asdict, dataclass
from typing import Literal

from telethon import errors, functions, types, utils

from .config import TelyxError
from .bot_api import redact
from .peers import NativePeer, describe_peer, peer_id


MembershipState = Literal["member", "admin", "creator", "restricted", "not_member", "unknown"]


@dataclass(frozen=True)
class Membership:
    peer: NativePeer
    user_id: int
    state: MembershipState
    is_member: bool | None
    basis: str
    provider_error: str | None = None
    migrated_peer_id: int | None = None


def _actor_id(actor):
    if type(actor) is not int or actor <= 0:
        raise TelyxError("verified_account_required")
    return actor


def _participant_identity(participant, actor):
    # A banned/left participant may be a channel peer, not a user.
    if isinstance(participant, (types.ChannelParticipantBanned, types.ChannelParticipantLeft)):
        if peer_id(participant.peer) != actor:
            raise TelyxError("membership_identity_mismatch")
    elif getattr(participant, "user_id", None) != actor:
        raise TelyxError("membership_identity_mismatch")


def _channel_state(participant, actor):
    kinds = (types.ChannelParticipant, types.ChannelParticipantSelf,
             types.ChannelParticipantAdmin, types.ChannelParticipantCreator,
             types.ChannelParticipantBanned, types.ChannelParticipantLeft)
    if not isinstance(participant, kinds):
        return "unknown", None, "unrecognized_channel_participant"
    _participant_identity(participant, actor)
    if isinstance(participant, types.ChannelParticipantCreator):
        return "creator", True, "channel_participant"
    if isinstance(participant, types.ChannelParticipantAdmin):
        return "admin", True, "channel_participant"
    if isinstance(participant, types.ChannelParticipantLeft):
        return "not_member", False, "channel_participant_left"
    if isinstance(participant, types.ChannelParticipantBanned):
        if not isinstance(participant.banned_rights, types.ChatBannedRights):
            return "unknown", None, "unrecognized_channel_rights"
        if participant.left or participant.banned_rights.view_messages:
            return "not_member", False, "channel_participant_banned"
        return "restricted", True, "channel_participant_restricted"
    return "member", True, "channel_participant"


def _basic_state(participant, actor):
    if not isinstance(participant, (types.ChatParticipant, types.ChatParticipantAdmin,
                                    types.ChatParticipantCreator)):
        return "unknown", None
    _participant_identity(participant, actor)
    if isinstance(participant, types.ChatParticipantCreator):
        return "creator", True
    if isinstance(participant, types.ChatParticipantAdmin):
        return "admin", True
    return "member", True


@dataclass(frozen=True)
class BasicSnapshot:
    participants: tuple
    complete: bool
    basis: str
    migrated_peer_id: int | None = None


async def basic_snapshot(client, peer, actor):
    """Verify one basic chat and its native participant snapshot."""
    def partial(basis, **details):
        return BasicSnapshot((), False, basis, **details)
    raw, _ = utils.resolve_id(peer.marked_id)
    response = await client(functions.messages.GetFullChatRequest(chat_id=raw))
    if not isinstance(response, types.messages.ChatFull) or not isinstance(response.full_chat, types.ChatFull):
        return partial("unrecognized_membership_response")
    full = response.full_chat
    if full.id != raw:
        raise TelyxError("membership_identity_mismatch")
    chats = [chat for chat in response.chats if isinstance(chat, (types.Chat, types.ChatForbidden, types.ChatEmpty))
             and peer_id(chat) == peer.marked_id]
    if len(chats) != 1:
        return partial("basic_group_identity_unavailable")
    actual = chats[0]
    if isinstance(actual, types.Chat) and actual.migrated_to is not None:
        try:
            migrated = peer_id(actual.migrated_to)
        except TelyxError:
            migrated = None
        return partial("basic_group_migrated", migrated_peer_id=migrated)
    participants = full.participants
    if not isinstance(participants, (types.ChatParticipants, types.ChatParticipantsForbidden)):
        return partial("unrecognized_membership_response")
    if participants.chat_id != raw:
        raise TelyxError("membership_identity_mismatch")
    if isinstance(participants, types.ChatParticipantsForbidden):
        subject = participants.self_participant
        if subject is None:
            return partial("basic_group_participants_unavailable")
        state, member = _basic_state(subject, actor)
        if not isinstance(actual, types.Chat) or actual.left or actual.deactivated:
            return partial("basic_group_membership_conflict")
        if state == "unknown":
            return partial("unrecognized_basic_participant")
        return BasicSnapshot((subject,), False, "basic_group_self_participant")
    if not isinstance(actual, types.Chat) or actual.deactivated:
        return partial("basic_group_unavailable")
    if participants.version != actual.version:
        return partial("basic_group_snapshot_conflict")
    known = (types.ChatParticipant, types.ChatParticipantAdmin, types.ChatParticipantCreator)
    members = tuple(item for item in participants.participants if isinstance(item,known)
                    and type(item.user_id) is int and item.user_id>0)
    ids = [item.user_id for item in members]
    if len(set(ids)) != len(ids) or (actor in ids and actual.left):
        return partial("basic_group_membership_conflict")
    complete = len(members) == len(participants.participants)
    return BasicSnapshot(members, complete, "basic_group_full_participants" if complete
                         else "unrecognized_basic_participant")


def channel_reference(entity, peer):
    try:
        channel = utils.get_input_channel(utils.get_input_peer(entity))
    except (ValueError, TypeError):
        return None
    if peer_id(channel) != peer.marked_id:
        raise TelyxError("membership_identity_mismatch")
    return channel


async def relationship(client, entity, actor_id, subject_id, subject_input):
    """One exact membership lookup, for self or another native subject."""
    actor = _actor_id(actor_id)
    peer = describe_peer(entity, actor_id=actor)

    def result(state, member, basis, *, participant=None, **details):
        return Membership(peer, subject_id, state, member, basis, **details), participant

    if peer.namespace == "user":
        raise TelyxError("membership_chat_required")
    if peer.kind == "monoforum":
        return result("unknown", None, "membership_semantics_unqualified")
    if peer.namespace == "channel":
        channel = channel_reference(entity,peer)
        if channel is None:
            return result("unknown", None, "channel_reference_unavailable")
        if not (subject_id == actor and isinstance(subject_input,types.InputPeerSelf)):
            if peer_id(subject_input) != subject_id:
                raise TelyxError("membership_identity_mismatch")
        try:
            response = await client(functions.channels.GetParticipantRequest(
                channel=channel, participant=subject_input))
        except errors.UserNotParticipantError as exc:
            return result("not_member", False, "provider_not_participant",
                          provider_error=type(exc).__name__)
        except (errors.ChannelPrivateError, errors.ChatAdminRequiredError) as exc:
            return result("unknown", None, "membership_readback_denied",
                          provider_error=type(exc).__name__)
        if not isinstance(response, types.channels.ChannelParticipant):
            return result("unknown", None, "unrecognized_membership_response")
        native = response.participant
        return result(*_channel_state(native, subject_id), participant=native)

    snapshot = await basic_snapshot(client,peer,actor)
    matches = [item for item in snapshot.participants if item.user_id == subject_id]
    if matches:
        state, member = _basic_state(matches[0], subject_id)
        return result(state, member, snapshot.basis, participant=matches[0])
    return result("not_member" if snapshot.complete else "unknown",
                  False if snapshot.complete else None, snapshot.basis,
                  migrated_peer_id=snapshot.migrated_peer_id)


async def read_membership(client, entity, actor_id):
    """Inspect ordinary chat membership, not Community linkage/membership."""
    actor = _actor_id(actor_id)
    peer = describe_peer(entity, actor_id=actor)
    if peer.kind == "community":
        # Community participant roles are available through relationship(),
        # but the actor's joined-Community state is a different native
        # inventory. The registered target uses community_membership().
        return Membership(peer, actor, "unknown", None, "membership_semantics_unqualified")
    return (await relationship(client, entity, actor, actor, types.InputPeerSelf()))[0]


def membership_request(entity, actor_id, action):
    peer = describe_peer(entity, actor_id=actor_id)
    if peer.namespace == "chat" and peer.kind == "basic_group":
        if action == "membership_join":
            raise TelyxError("basic_group_invite_required")
        if not isinstance(entity, types.Chat) or entity.migrated_to is not None:
            raise TelyxError("membership_peer_unavailable")
        return functions.messages.DeleteChatUserRequest(
            chat_id=entity.id, user_id=types.InputUserSelf(), revoke_history=False)
    if peer.kind not in ("supergroup", "broadcast", "gigagroup"):
        raise TelyxError("membership_semantics_unqualified")
    try:
        channel = utils.get_input_channel(utils.get_input_peer(entity))
    except (ValueError, TypeError):
        raise TelyxError("channel_reference_unavailable") from None
    if peer_id(channel) != peer.marked_id:
        raise TelyxError("membership_identity_mismatch")
    method = (functions.channels.JoinChannelRequest if action == "membership_join"
              else functions.channels.LeaveChannelRequest)
    return method(channel)


async def change_membership(client, entity, actor_id, action, request, check_context, *, authorize=lambda: None):
    """Native mutation plus exact readback, under caller's durable intent.

    Pending approval confirms only a submitted request. An unavailable
    readback after submission is uncertain, never a false provider rejection.
    """
    desired = action == "membership_join"
    check_context()
    before = await read_membership(client, entity, actor_id)
    check_context()
    authorize()
    if before.is_member is desired:
        return {**asdict(before), "transition": "already_in_requested_state"}
    try:
        await client(request)
    except errors.InviteRequestSentError:
        if not desired:
            raise TelyxError("membership_effect_unconfirmed") from None
        check_context()
        return {"peer": asdict(before.peer), "user_id": actor_id,
                "state": "pending_approval", "is_member": None,
                "basis": "provider_invite_request_sent", "transition": "request_submitted"}
    except (errors.UserAlreadyParticipantError, errors.UserNotParticipantError):
        # Read authoritative membership rather than treating a rejection as
        # proof of the desired state, including concurrent membership changes.
        pass
    try:
        check_context()
        after = await read_membership(client, entity, actor_id)
        check_context()
    except Exception as exc:
        raise TelyxError("membership_readback_unavailable", error_type=type(exc).__name__) from None
    if after.is_member is not desired:
        raise TelyxError("membership_effect_unconfirmed", observed_state=after.state,
                         basis=after.basis)
    return {**asdict(after), "transition": "requested_state_verified"}


@dataclass(frozen=True)
class InviteInspection:
    peer: NativePeer | None
    state: Literal["already_joined", "preview_only", "invite_info", "unknown"]
    requires_approval: bool | None
    subscription_required: bool | None
    title: str | None = None
    participants_count: int | None = None


async def read_invite(client, invite_hash, actor_id):
    """Inspect a private invite without joining or recording its secret."""
    actor = _actor_id(actor_id)
    response = await client(functions.messages.CheckChatInviteRequest(hash=invite_hash))
    def label(entity):
        value = getattr(entity,"title",None)
        return redact(value.replace(invite_hash,"[private invite]")) if isinstance(value,str) else None
    if isinstance(response, (types.ChatInviteAlready, types.ChatInvitePeek)):
        peer = describe_peer(response.chat, actor_id=actor)
        if peer.namespace == "user":
            raise TelyxError("membership_identity_mismatch")
        if isinstance(response, types.ChatInviteAlready):
            if (peer.representation != "full" or getattr(response.chat, "left", False)
                    or getattr(response.chat, "deactivated", False)
                    or getattr(response.chat, "migrated_to", None) is not None):
                return InviteInspection(peer, "unknown", None, None, label(response.chat))
            return InviteInspection(peer, "already_joined", None, None, label(response.chat),
                                    getattr(response.chat,"participants_count",None))
        # Peek grants temporary observation, not membership or authority.
        return InviteInspection(peer, "preview_only", None, None, label(response.chat),
                                getattr(response.chat,"participants_count",None))
    if isinstance(response, types.ChatInvite):
        # A normal invite preview contains no stable peer ID. Approval
        # requirement is NOT evidence that a join request was submitted.
        return InviteInspection(None, "invite_info", bool(response.request_needed),
                                bool(response.subscription_pricing is not None or
                                     response.subscription_form_id is not None),
                                label(response), response.participants_count)
    return InviteInspection(None, "unknown", None, None)


async def join_invite(client, invite_hash, actor_id, before, check_context, check_authority, *, expected_peer=None):
    """Import the exact invite and verify fresh provider evidence.

    Never guess the destination from arbitrary Updates.chats (which can
    contain unrelated chats), or record the private hash. The supplied
    callbacks preserve current actor and effective grant at submission.
    """
    check_context()
    observed=before.peer.marked_id if before.peer else None
    if expected_peer is not None and observed is not None and observed!=expected_peer:
        raise TelyxError("invite_identity_changed")
    check_authority(expected_peer if expected_peer is not None else observed)
    if before.state == "already_joined":
        return {**asdict(before), "transition": "already_in_requested_state", "is_member": True}
    try:
        await client(functions.messages.ImportChatInviteRequest(hash=invite_hash))
    except errors.InviteRequestSentError:
        check_context()
        return {**asdict(before), "state": "pending_approval",
                "is_member": None, "transition": "request_submitted"}
    except errors.UserAlreadyParticipantError:
        pass
    try:
        check_context()
        after = await read_invite(client, invite_hash, actor_id)
        check_context()
    except Exception as exc:
        raise TelyxError("invite_readback_unavailable", error_type=type(exc).__name__) from None
    if (after.state != "already_joined" or after.peer is None
            or (before.peer is not None and before.peer.marked_id != after.peer.marked_id)
            or (expected_peer is not None and expected_peer!=after.peer.marked_id)):
        raise TelyxError("invite_effect_unconfirmed")
    return {**asdict(after), "transition": "requested_state_verified", "is_member": True}
