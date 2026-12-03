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
        subject = participant.peer
        if not isinstance(subject, types.PeerUser) or subject.user_id != actor:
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


async def read_membership(client, entity, actor_id):
    """Inspect the selected user's own relationship to one exact peer."""
    actor = _actor_id(actor_id)
    peer = describe_peer(entity, actor_id=actor)

    def result(state, member, basis, **details):
        return Membership(peer, actor, state, member, basis, **details)

    if peer.namespace == "user":
        raise TelyxError("membership_chat_required")
    # These newer peer kinds have their own provider semantics. Identity
    # recognition does not establish that ordinary group membership applies.
    if peer.kind in ("community", "monoforum"):
        return result("unknown", None, "membership_semantics_unqualified")
    if peer.namespace == "channel":
        try:
            # Validate the SDK's general-purpose access-hash requirements;
            # do not turn a min entity or an absent hash into a guessed one.
            channel = utils.get_input_channel(utils.get_input_peer(entity))
        except (ValueError, TypeError):
            return result("unknown", None, "channel_reference_unavailable")
        if peer_id(channel) != peer.marked_id:
            raise TelyxError("membership_identity_mismatch")
        try:
            response = await client(functions.channels.GetParticipantRequest(
                channel=channel, participant=types.InputPeerSelf()))
        except errors.UserNotParticipantError as exc:
            return result("not_member", False, "provider_not_participant",
                          provider_error=type(exc).__name__)
        except (errors.ChannelPrivateError, errors.ChatAdminRequiredError) as exc:
            # Private can mean absent membership, ban, or inaccessible
            # metadata. Admin denial is not evidence of nonmembership.
            return result("unknown", None, "membership_readback_denied",
                          provider_error=type(exc).__name__)
        if not isinstance(response, types.channels.ChannelParticipant):
            return result("unknown", None, "unrecognized_membership_response")
        return result(*_channel_state(response.participant, actor))

    raw, _ = utils.resolve_id(peer.marked_id)
    response = await client(functions.messages.GetFullChatRequest(chat_id=raw))
    if not isinstance(response, types.messages.ChatFull) or not isinstance(response.full_chat, types.ChatFull):
        return result("unknown", None, "unrecognized_membership_response")
    full = response.full_chat
    if full.id != raw:
        raise TelyxError("membership_identity_mismatch")
    chats = [chat for chat in response.chats if isinstance(chat, (types.Chat, types.ChatForbidden, types.ChatEmpty))
             and peer_id(chat) == peer.marked_id]
    if len(chats) != 1:
        return result("unknown", None, "basic_group_identity_unavailable")
    actual = chats[0]
    if isinstance(actual, types.Chat) and actual.migrated_to is not None:
        try:
            migrated = peer_id(actual.migrated_to)
        except TelyxError:
            migrated = None
        # A migration is a different resource, not permission to follow it.
        return result("unknown", None, "basic_group_migrated", migrated_peer_id=migrated)
    participants = full.participants
    if not isinstance(participants, (types.ChatParticipants, types.ChatParticipantsForbidden)):
        return result("unknown", None, "unrecognized_membership_response")
    if participants.chat_id != raw:
        raise TelyxError("membership_identity_mismatch")
    if isinstance(participants, types.ChatParticipantsForbidden):
        # No complete list; only an explicit self-participant can establish
        # a role. A forbidden representation alone proves no membership state.
        if participants.self_participant is None:
            return result("unknown", None, "basic_group_participants_unavailable")
        state, member = _basic_state(participants.self_participant, actor)
        if not isinstance(actual, types.Chat) or actual.left or actual.deactivated:
            return result("unknown", None, "basic_group_membership_conflict")
        return result(state, member, "basic_group_self_participant")
    if not isinstance(actual, types.Chat) or actual.deactivated:
        return result("unknown", None, "basic_group_unavailable")
    # Telegram basic-group participant and entity versions represent the
    # same sequence. Do not infer absence from an inconsistent snapshot.
    if participants.version != actual.version:
        return result("unknown", None, "basic_group_snapshot_conflict")
    members = [participant for participant in participants.participants
               if getattr(participant, "user_id", None) == actor]
    if len(members) > 1 or (members and actual.left):
        return result("unknown", None, "basic_group_membership_conflict")
    if not members:
        # Unknown constructors must not become false negative proof.
        known = (types.ChatParticipant, types.ChatParticipantAdmin, types.ChatParticipantCreator)
        if any(not isinstance(participant, known) for participant in participants.participants):
            return result("unknown", None, "unrecognized_basic_participant")
        return result("not_member", False, "basic_group_full_participants")
    state, member = _basic_state(members[0], actor)
    return result(state, member, "basic_group_full_participants")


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


async def change_membership(client, entity, actor_id, action, request, check_context):
    """Native mutation plus exact readback, under caller's durable intent.

    Pending approval confirms only a submitted request. An unavailable
    readback after submission is uncertain, never a false provider rejection.
    """
    desired = action == "membership_join"
    check_context()
    before = await read_membership(client, entity, actor_id)
    check_context()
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


async def read_invite(client, invite_hash, actor_id):
    """Inspect a private invite without joining or recording its secret."""
    actor = _actor_id(actor_id)
    response = await client(functions.messages.CheckChatInviteRequest(hash=invite_hash))
    if isinstance(response, (types.ChatInviteAlready, types.ChatInvitePeek)):
        peer = describe_peer(response.chat, actor_id=actor)
        if peer.namespace == "user":
            raise TelyxError("membership_identity_mismatch")
        if isinstance(response, types.ChatInviteAlready):
            if (peer.representation != "full" or getattr(response.chat, "left", False)
                    or getattr(response.chat, "deactivated", False)
                    or getattr(response.chat, "migrated_to", None) is not None):
                return InviteInspection(peer, "unknown", None, None)
            return InviteInspection(peer, "already_joined", None, None)
        # Peek grants temporary observation, not membership or authority.
        return InviteInspection(peer, "preview_only", None, None)
    if isinstance(response, types.ChatInvite):
        # A normal invite preview contains no stable peer ID. Approval
        # requirement is NOT evidence that a join request was submitted.
        return InviteInspection(None, "invite_info", bool(response.request_needed),
                                bool(response.subscription_pricing is not None or
                                     response.subscription_form_id is not None))
    return InviteInspection(None, "unknown", None, None)
