# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Normalize explicit native update families without retaining raw TL objects.

The existing event journal owns local cursors and retention. A provider
observation is not an authoritative post-mutation readback or completeness
proof. Only native scoped identities are routed to peer streams.
"""
from hashlib import sha256

from telethon import types

from .bot_api import redact_json
from .config import TelyxError
from .native_notifications import notification_projection
from .native_content_utilities import transcription_event_fields
from .native_participants import rights_projection
from .native_membership import _basic_state,_channel_state
from .native_suggested import price_metadata,utc_date
from .peers import peer_id


SUPPORTED_UPDATES=(
    types.UpdateBotChatInviteRequester,types.UpdateBotStopped,types.UpdateChannel,
    types.UpdateChannelParticipant,types.UpdateChannelReadMessagesContents,types.UpdateChannelTooLong,
    types.UpdateChannelUserTyping,types.UpdateChat,types.UpdateChatDefaultBannedRights,
    types.UpdateChatParticipant,types.UpdateChatParticipantAdd,types.UpdateChatParticipantAdmin,
    types.UpdateChatParticipantDelete,types.UpdateChatParticipants,types.UpdateChatUserTyping,
    types.UpdateDialogFilter,types.UpdateDialogFilterOrder,types.UpdateDialogFilters,
    types.UpdateDialogPinned,types.UpdateDialogUnreadMark,types.UpdateDraftMessage,
    types.UpdateNewScheduledMessage,types.UpdateDeleteScheduledMessages,
    types.UpdateQuickReplies,types.UpdateNewQuickReply,types.UpdateDeleteQuickReply,
    types.UpdateQuickReplyMessage,types.UpdateDeleteQuickReplyMessages,
    types.UpdateFolderPeers,types.UpdateMessagePoll,types.UpdateMessageReactions,types.UpdateTranscribedAudio,
    types.UpdateNewAuthorization,types.UpdateNewChannelMessage,types.UpdateNewMessage,
    types.UpdateNotifySettings,types.UpdatePeerBlocked,types.UpdatePeerHistoryTTL,
    types.UpdatePendingJoinRequests,types.UpdatePinnedChannelMessages,types.UpdatePinnedDialogs,
    types.UpdatePinnedMessages,types.UpdatePrivacy,types.UpdatePtsChanged,
    types.UpdateReadChannelDiscussionInbox,types.UpdateReadChannelDiscussionOutbox,types.UpdateReadChannelInbox,
    types.UpdateReadChannelOutbox,types.UpdateReadHistoryInbox,types.UpdateReadHistoryOutbox,
    types.UpdateReadMonoForumInbox,types.UpdateReadMonoForumOutbox,types.UpdateUser,
    types.UpdateUserName,types.UpdateUserPhone,types.UpdateUserStatus,
    types.UpdateUserTyping,types.UpdateAutoSaveSettings,types.UpdateSavedRingtones,
    types.UpdateRecentEmojiStatuses,types.UpdateStarsBalance,types.UpdateUserEmojiStatus,types.UpdateConfig,
    types.UpdateSavedDialogPinned,types.UpdatePinnedSavedDialogs,types.UpdateSavedReactionTags,
    types.UpdatePeerSettings,types.UpdatePaidReactionPrivacy,types.UpdateContactsReset,
    types.UpdateNewEphemeralMessage,types.UpdateEditEphemeralMessage,types.UpdateDeleteEphemeralMessages,
    types.UpdateStory,types.UpdateReadStories,
)

def native_stamp(value):
    return value.isoformat() if value is not None else None


def channel(raw):
    return peer_id(types.PeerChannel(raw))


def chat(raw):
    return peer_id(types.PeerChat(raw))


def user(raw):
    return peer_id(types.PeerUser(raw))


def native_cursor(update):
    cursor={name:getattr(update,name) for name in ("pts","pts_count","qts","version")
            if type(getattr(update,name,None)) is int}
    date=getattr(update,"date",None)
    if date is not None:
        cursor["date"]=native_stamp(date)
    return cursor


def participant_state(native,subject,basic):
    if native is None:
        return None
    state,member=(_basic_state(native,subject) if basic else _channel_state(native,subject)[:2])
    return {"state":state,"is_member":member,
            "admin_rights":rights_projection(getattr(native,"admin_rights",None),types.ChatAdminRights),
            "banned_rights":rights_projection(getattr(native,"banned_rights",None),types.ChatBannedRights)}


def dialog_peer(native):
    if isinstance(native,types.DialogPeer):
        return peer_id(native.peer)
    if isinstance(native,types.DialogPeerCommunity):
        return channel(native.community_id)
    return None


def thread_fields(native):
    result={}
    topic=getattr(native,"top_msg_id",None)
    thread=getattr(native,"saved_peer_id",None)
    if topic is not None:
        result["topic_id"]=topic
    if thread is not None:
        result["thread_peer_id"]=peer_id(thread)
    return result


def reaction_summary(native):
    if isinstance(native,types.ReactionEmoji):
        return {"kind":"emoji","emoji":native.emoticon}
    if isinstance(native,types.ReactionCustomEmoji):
        return {"kind":"custom_emoji","document_id":native.document_id}
    if isinstance(native,types.ReactionPaid):
        return {"kind":"paid"}
    return {"kind":"unknown","native_type":type(native).__name__}


def normalize(update,actor):
    """Return (marked_peer_or_None, safe_event) for each exact observed scope.

    None denotes the verified actor's account-level stream, not an unknown
    peer. A peerless poll/read receipt cannot be guessed from a numeric ID.
    """
    if not isinstance(update,SUPPORTED_UPDATES):
        return
    event_type=type(update).__name__
    cursor=native_cursor(update)
    def row(marked,kind,**fields):
        value={"kind":kind,"native_type":event_type,"basis":"native_update",
               **({"native_cursor":cursor} if cursor else {}),**fields}
        if marked is not None:
            value["marked_id"]=marked
        return marked,redact_json(value)
    if isinstance(update,types.UpdateStory):
        item=update.story
        if not isinstance(item,(types.StoryItem,types.StoryItemSkipped,types.StoryItemDeleted)) or type(item.id) is not int or item.id<=0:
            raise ValueError("invalid native story observation")
        yield row(peer_id(update.peer),"story_deleted" if isinstance(item,types.StoryItemDeleted) else "story_changed",
                  story_id=item.id,representation=type(item).__name__,readback_required=True)
    elif isinstance(update,types.UpdateReadStories):
        if type(update.max_id) is not int or update.max_id<0:
            raise ValueError("invalid native story read pointer")
        yield row(peer_id(update.peer),"story_read_pointer_changed",max_story_id=update.max_id,readback_required=True)
    elif isinstance(update,(types.UpdateNewEphemeralMessage,types.UpdateEditEphemeralMessage)):
        message=update.message
        if (not isinstance(message,types.EphemeralMessage) or type(message.id) is not int
                or type(message.receiver_id) is not int or message.receiver_id<=0):
            raise ValueError("invalid native ephemeral message observation")
        # Do not invent a peer when Telegram omits the peer from its native
        # ephemeral envelope. This is not a persistent history message.
        marked=peer_id(message.peer_id) if message.peer_id is not None else None
        sender=peer_id(message.from_id)
        fields={"ephemeral_message_id":message.id,"receiver_user_id":message.receiver_id,
                "receiver_is_observer":message.receiver_id==actor,
                "sender_marked_id":sender,"outgoing":bool(message.out),
                "message_date":native_stamp(message.date),"persistent_message":False,
                "text_sha256":sha256(message.message.encode("utf-8")).hexdigest(),
                "has_media":message.media is not None}
        if message.top_msg_id is not None:
            fields["topic_id"]=message.top_msg_id
        if message.anchor_msg_id is not None:
            fields["anchor_message_id"]=message.anchor_msg_id
        from .message_content import native_rich_metadata
        rich=native_rich_metadata(message.rich_message)
        if rich is not None:
            fields["native_rich_content"]=rich
        yield row(marked,"ephemeral_message_new" if isinstance(update,types.UpdateNewEphemeralMessage)
                  else "ephemeral_message_edit",**fields)
    elif isinstance(update,types.UpdateDeleteEphemeralMessages):
        if any(type(mid) is not int for mid in update.ids):
            raise ValueError("invalid native ephemeral removal")
        yield row(peer_id(update.peer),"ephemeral_messages_deleted",
                  ephemeral_message_ids=list(update.ids),persistent_message=False)
    elif isinstance(update,types.UpdateSavedDialogPinned):
        if not isinstance(update.peer,types.DialogPeer):
            raise TelyxError("saved_dialog_update_identity_unconfirmed")
        yield row(None,"saved_dialog_pin_changed",saved_peer_id=peer_id(update.peer.peer),
                  pinned=bool(update.pinned),readback_required=True)
    elif isinstance(update,types.UpdatePinnedSavedDialogs):
        # An order vector can contain peers outside a Custom Access grant.
        # Retain the invalidation, retrieve the scoped inventory separately.
        yield row(None,"saved_dialog_order_changed",readback_required=True)
    elif isinstance(update,types.UpdateSavedReactionTags):
        yield row(None,"saved_reaction_tags_changed",readback_required=True)
    elif isinstance(update,types.UpdatePeerSettings):
        # The native action bar may contain private links, unrelated
        # identities and phone-derived details. Observe invalidation only.
        yield row(peer_id(update.peer),"peer_settings_changed",readback_required=True)
    elif isinstance(update,types.UpdatePaidReactionPrivacy):
        yield row(None,"account_paid_reaction_privacy_changed",readback_required=True)
    elif isinstance(update,types.UpdateContactsReset):
        yield row(None,"account_contacts_changed",readback_required=True)
    elif isinstance(update,types.UpdateConfig):
        yield row(None,"account_config_changed",readback_required=True)
    elif isinstance(update,types.UpdateStarsBalance):
        from .native_entitlements import amount
        yield row(None,"account_stars_changed",balance=amount(update.balance),readback_required=True)
    elif isinstance(update,(types.UpdateAutoSaveSettings,types.UpdateSavedRingtones,types.UpdateRecentEmojiStatuses)):
        kind={types.UpdateAutoSaveSettings:"account_autosave_changed",
              types.UpdateSavedRingtones:"account_ringtones_changed",
              types.UpdateRecentEmojiStatuses:"account_emoji_statuses_changed"}[type(update)]
        yield row(None,kind,readback_required=True)
    elif isinstance(update,types.UpdateUserEmojiStatus):
        marked=user(update.user_id)
        yield row(None if marked==actor else marked,
                  "account_profile_changed" if marked==actor else "peer_profile_changed",
                  emoji_status_type=type(update.emoji_status).__name__,readback_required=True)
    elif isinstance(update,(types.UpdateQuickReplies,types.UpdateNewQuickReply,types.UpdateDeleteQuickReply,
                          types.UpdateQuickReplyMessage,types.UpdateDeleteQuickReplyMessages)):
        fields={"readback_required":True}
        if isinstance(update,types.UpdateQuickReplies):
            fields["shortcut_ids"]=[item.shortcut_id for item in update.quick_replies if isinstance(item,types.QuickReply)]
        elif isinstance(update,types.UpdateNewQuickReply):
            fields["shortcut_id"]=update.quick_reply.shortcut_id
        elif isinstance(update,types.UpdateQuickReplyMessage):
            message=update.message
            if (not isinstance(message,types.Message) or peer_id(message.peer_id)!=actor
                    or message.quick_reply_shortcut_id is None):
                raise ValueError("invalid quick reply observation")
            fields.update(shortcut_id=message.quick_reply_shortcut_id,shortcut_message_id=message.id)
        else:
            fields["shortcut_id"]=update.shortcut_id
            if isinstance(update,types.UpdateDeleteQuickReplyMessages):
                fields["shortcut_message_ids"]=list(update.messages)
        yield row(None,"quick_reply_changed",**fields)
    elif isinstance(update,types.UpdateNewScheduledMessage):
        message=update.message
        if isinstance(message,types.Message) and message.id>0:
            fields=thread_fields(message)
            header=message.reply_to
            if isinstance(header,types.MessageReplyHeader) and header.forum_topic:
                fields["topic_id"]=header.reply_to_top_id or header.reply_to_msg_id
            yield row(peer_id(message.peer_id),"scheduled_message_changed",scheduled_id=message.id,
                      schedule_at=native_stamp(message.date),repeat_period=message.schedule_repeat_period,
                      video_processing_pending=bool(message.video_processing_pending),**fields)
    elif isinstance(update,types.UpdateDeleteScheduledMessages):
        # Removal notices identify a queue, not an ordinary message deletion.
        scheduled=list(update.messages)
        sent=list(update.sent_messages or [])
        if (any(type(i) is not int or i<=0 for i in scheduled+sent)
                or len(set(scheduled))!=len(scheduled)
                or (sent and (len(sent)!=len(scheduled) or len(set(sent))!=len(sent)))):
            raise ValueError("invalid scheduled removal observation")
        yield row(peer_id(update.peer),"scheduled_queue_changed",scheduled_ids=scheduled,
                  sent_message_ids=sent,readback_required=True)
    elif isinstance(update,(types.UpdateChannelParticipant,types.UpdateChatParticipant)):
        basic=isinstance(update,types.UpdateChatParticipant)
        marked=chat(update.chat_id) if basic else channel(update.channel_id)
        subject=user(update.user_id)
        yield row(marked,"participant_update",participant_id=subject,actor_id=user(update.actor_id),
                  previous=participant_state(update.prev_participant,subject,basic),
                  current=participant_state(update.new_participant,subject,basic),
                  invitation_present=update.invite is not None)
    elif isinstance(update,(types.UpdateChatParticipantAdd,types.UpdateChatParticipantDelete,types.UpdateChatParticipantAdmin)):
        fields={"participant_id":user(update.user_id)}
        if isinstance(update,types.UpdateChatParticipantAdmin):
            fields["admin"]=bool(update.is_admin)
        else:
            fields["membership_added"]=isinstance(update,types.UpdateChatParticipantAdd)
        yield row(chat(update.chat_id),"participant_update",**fields)
    elif isinstance(update,types.UpdateChatParticipants):
        native=update.participants
        if isinstance(native,(types.ChatParticipants,types.ChatParticipantsForbidden)):
            yield row(chat(native.chat_id),"participant_snapshot_changed",readback_required=True)
    elif isinstance(update,types.UpdateChatDefaultBannedRights):
        yield row(peer_id(update.peer),"chat_permissions",rights=rights_projection(update.default_banned_rights,types.ChatBannedRights))
    elif isinstance(update,(types.UpdateReadHistoryInbox,types.UpdateReadHistoryOutbox,
                            types.UpdateReadChannelInbox,types.UpdateReadChannelOutbox,
                            types.UpdateReadChannelDiscussionInbox,types.UpdateReadChannelDiscussionOutbox,
                            types.UpdateReadMonoForumInbox,types.UpdateReadMonoForumOutbox)):
        marked=channel(update.channel_id) if hasattr(update,"channel_id") else peer_id(update.peer)
        fields=thread_fields(update)
        fields["direction"]="inbox" if event_type.endswith("Inbox") else "outbox"
        fields["max_id"]=update.read_max_id if hasattr(update,"read_max_id") else update.max_id
        if hasattr(update,"still_unread_count"):
            fields["still_unread_count"]=update.still_unread_count
        yield row(marked,"history_read",**fields)
    elif isinstance(update,types.UpdateChannelReadMessagesContents):
        yield row(channel(update.channel_id),"message_contents_read",message_ids=list(update.messages),**thread_fields(update))
    elif isinstance(update,(types.UpdatePinnedMessages,types.UpdatePinnedChannelMessages)):
        marked=channel(update.channel_id) if hasattr(update,"channel_id") else peer_id(update.peer)
        yield row(marked,"messages_pinned",message_ids=list(update.messages),pinned=bool(update.pinned))
    elif isinstance(update,(types.UpdateDialogPinned,types.UpdateDialogUnreadMark)):
        marked=dialog_peer(update.peer)
        if marked is not None:
            if isinstance(update,types.UpdateDialogPinned):
                yield row(marked,"dialog_pin",pinned=bool(update.pinned),folder_id=update.folder_id)
            else:
                yield row(marked,"dialog_unread_mark",unread=bool(update.unread),**thread_fields(update))
    elif isinstance(update,types.UpdatePinnedDialogs):
        # The order may be absent; even an explicit order is not a full
        # current dialog snapshot. Keep only account-level invalidation.
        yield row(None,"dialog_order_changed",folder_id=update.folder_id,readback_required=True)
    elif isinstance(update,types.UpdateFolderPeers):
        for item in update.folder_peers:
            yield row(peer_id(item.peer),"dialog_folder",folder_id=item.folder_id)
    elif isinstance(update,types.UpdateNotifySettings):
        native=update.peer
        if isinstance(native,(types.NotifyPeer,types.NotifyForumTopic)):
            yield row(peer_id(native.peer),"notification_settings",
                      **thread_fields(native),**notification_projection(update.notify_settings))
        elif isinstance(native,types.NotifyCommunity):
            yield row(channel(native.community_id),"notification_settings",**notification_projection(update.notify_settings))
        elif isinstance(native,(types.NotifyUsers,types.NotifyChats,types.NotifyBroadcasts)):
            yield row(None,"account_notification_settings",category={types.NotifyUsers:"users",
                types.NotifyChats:"chats",types.NotifyBroadcasts:"broadcasts"}[type(native)],
                **notification_projection(update.notify_settings))
    elif isinstance(update,types.UpdateDraftMessage):
        draft=update.draft
        if isinstance(draft,(types.DraftMessage,types.DraftMessageEmpty)):
            # A draft notification records presence/change; read the exact
            # scoped draft for text/media/reply details when needed.
            yield row(peer_id(update.peer),"draft_changed",has_draft=isinstance(draft,types.DraftMessage),
                      **thread_fields(update),readback_required=True)
    elif isinstance(update,types.UpdateTranscribedAudio):
        yield row(peer_id(update.peer),"message_transcription",**transcription_event_fields(update))
    elif isinstance(update,types.UpdateMessageReactions):
        native=update.reactions
        if isinstance(native,types.MessageReactions):
            context=thread_fields(update)
            marked=peer_id(update.peer)
            if marked==actor and "thread_peer_id" in context:
                context["saved_peer_id"]=context.pop("thread_peer_id")
            yield row(marked,"message_reactions",message_id=update.msg_id,
                      reactions=[{**reaction_summary(item.reaction),"count":item.count,
                                  "chosen_order":item.chosen_order} for item in native.results
                                 if isinstance(item,types.ReactionCount)],
                      complete=not bool(native.min) and all(isinstance(item,types.ReactionCount) for item in native.results),
                      **({"reactions_as_tags":bool(native.reactions_as_tags)} if marked==actor else {}),
                      **context)
    elif isinstance(update,types.UpdateMessagePoll):
        if update.peer is not None and update.msg_id is not None:
            results=update.results
            yield row(peer_id(update.peer),"message_poll",message_id=update.msg_id,poll_id=update.poll_id,
                      total_voters=results.total_voters,complete=results.results is not None and not bool(results.min)
                      and all(isinstance(item,types.PollAnswerVoters) for item in results.results),
                      # Native answer identifiers are binary, not answer indexes.
                      answers=[{"option_sha256":sha256(item.option).hexdigest(),"voters":item.voters,
                                "chosen":bool(item.chosen),"correct":bool(item.correct)}
                               for item in (results.results or []) if isinstance(item,types.PollAnswerVoters)],
                      **thread_fields(update))
    elif isinstance(update,(types.UpdateUserTyping,types.UpdateChatUserTyping,types.UpdateChannelUserTyping)):
        if isinstance(update,types.UpdateUserTyping):
            marked=subject=user(update.user_id)
        else:
            marked=channel(update.channel_id) if hasattr(update,"channel_id") else chat(update.chat_id)
            subject=peer_id(update.from_id)
        action=update.action
        fields=thread_fields(update)
        # Live response drafts arrive in the ordinary typing update family,
        # not UpdateDraftMessage (the user's saved composer draft). Keep
        # the existing kind and action name, but retain scoped correlation
        # evidence without retaining the transient raw content.
        if isinstance(action,(types.SendMessageTextDraftAction,types.SendMessageRichMessageDraftAction,
                              types.SendMessageStopDraftAction)):
            if type(action.random_id) is not int:
                raise ValueError("invalid native live draft identity")
            fields.update(native_draft_id=str(action.random_id),persistent_message=False)
            if isinstance(action,types.SendMessageTextDraftAction):
                fields["text_sha256"]=sha256(action.text.text.encode("utf-8")).hexdigest()
            elif isinstance(action,types.SendMessageRichMessageDraftAction):
                from .message_content import native_rich_metadata
                rich=native_rich_metadata(action.rich_message)
                if rich is not None:
                    fields["native_rich_content"]=rich
            if not isinstance(action,types.SendMessageStopDraftAction):
                fields.update(can_stop=bool(action.can_stop),keep_on_stop=bool(action.keep_on_stop))
        yield row(marked,"typing",participant_id=subject,action=type(action).__name__,**fields)
    elif isinstance(update,types.UpdatePendingJoinRequests):
        yield row(peer_id(update.peer),"join_requests",pending_count=update.requests_pending,readback_required=True)
    elif isinstance(update,types.UpdateBotChatInviteRequester):
        yield row(peer_id(update.peer),"join_request",participant_id=user(update.user_id),invitation_present=True,
                  readback_required=True)
    elif isinstance(update,types.UpdatePeerBlocked):
        yield row(peer_id(update.peer_id),"peer_blocked",blocked=bool(update.blocked),
                  blocked_my_stories=bool(update.blocked_my_stories_from))
    elif isinstance(update,types.UpdatePeerHistoryTTL):
        yield row(peer_id(update.peer),"history_ttl",ttl_period=update.ttl_period or 0)
    elif isinstance(update,(types.UpdateChannel,types.UpdateChat)):
        marked=channel(update.channel_id) if isinstance(update,types.UpdateChannel) else chat(update.chat_id)
        yield row(marked,"peer_changed",readback_required=True)
    elif isinstance(update,(types.UpdateUser,types.UpdateUserName,types.UpdateUserPhone,types.UpdateUserStatus)):
        marked=user(update.user_id)
        fields={"readback_required":True}
        if isinstance(update,types.UpdateUserStatus):
            fields["status_type"]=type(update.status).__name__
        # Do not retain phone numbers or raw profile payload.
        yield row(None if marked==actor else marked,"account_profile_changed" if marked==actor else "peer_profile_changed",**fields)
    elif isinstance(update,types.UpdateBotStopped):
        yield row(user(update.user_id),"bot_stopped",stopped=bool(update.stopped))
    elif isinstance(update,types.UpdatePrivacy):
        yield row(None,"account_privacy_changed",privacy_key=type(update.key).__name__,readback_required=True)
    elif isinstance(update,types.UpdateNewAuthorization):
        yield row(None,"account_authorization_changed",unconfirmed=bool(update.unconfirmed),readback_required=True)
    elif isinstance(update,(types.UpdateDialogFilter,types.UpdateDialogFilterOrder,types.UpdateDialogFilters)):
        fields={}
        if isinstance(update,types.UpdateDialogFilter):
            fields["folder_id"]=update.id
        yield row(None,"account_folders_changed",readback_required=True,**fields)
    elif isinstance(update,types.UpdateChannelTooLong):
        yield row(channel(update.channel_id),"provider_gap_signal",readback_required=True)
    elif isinstance(update,types.UpdatePtsChanged):
        yield row(None,"provider_gap_signal",readback_required=True)
    elif isinstance(update,(types.UpdateNewMessage,types.UpdateNewChannelMessage)):
        # Telethon NewMessage omits service messages. Do not emit ordinary
        # messages here: those already use the established observer.
        message=update.message
        if isinstance(message,types.MessageService):
            marked=peer_id(message.peer_id)
            action=message.action
            fields={"message_id":message.id,"service_action":type(action).__name__,
                    "outgoing":bool(message.out)}
            if message.from_id is not None:
                fields["sender_id"]=peer_id(message.from_id)
            if message.saved_peer_id is not None:
                fields["thread_peer_id"]=peer_id(message.saved_peer_id)
            if isinstance(action,types.MessageActionChatAddUser):
                fields["participant_ids"]=[user(identifier) for identifier in action.users]
            elif isinstance(action,types.MessageActionChatDeleteUser):
                fields["participant_id"]=user(action.user_id)
            elif isinstance(action,(types.MessageActionRequestedPeer,types.MessageActionRequestedPeerSentMe)):
                from .native_bot_interactions import shared_peer_fields
                fields.update(shared_peer_fields(action))
            elif isinstance(action,types.MessageActionManagedBotCreated):
                fields["participant_id"]=user(action.bot_id)
            elif isinstance(action,(types.MessageActionChangeCommunity,types.MessageActionChatJoinedViaCommunity)):
                raw=action.community_id
                if raw is None and isinstance(action,types.MessageActionChangeCommunity):
                    fields["community_marked_id"]=None
                elif type(raw) is int and raw>0:
                    fields["community_marked_id"]=channel(raw)
                fields["readback_required"]=True
            elif isinstance(action,types.MessageActionChatEditPhoto):
                if isinstance(action.photo,types.Photo):
                    fields["photo_id"]=action.photo.id
                    fields["has_video"]=bool(action.photo.video_sizes)
                fields["readback_required"]=True
            elif isinstance(action,types.MessageActionChatDeletePhoto):
                fields["photo_id"]=None
                fields["readback_required"]=True
            elif isinstance(action,types.MessageActionChatMigrateTo):
                fields["destination_marked_id"]=channel(action.channel_id)
            elif isinstance(action,types.MessageActionChannelMigrateFrom):
                fields["source_marked_id"]=chat(action.chat_id)
            elif isinstance(action,types.MessageActionSuggestedPostApproval):
                fields["suggested_post_decision"]={"rejected":bool(action.rejected),
                    "balance_too_low":bool(action.balance_too_low),
                    "schedule_at":utc_date(action.schedule_date),"price":price_metadata(action.price),
                    "has_reject_comment":action.reject_comment is not None}
            elif isinstance(action,types.MessageActionSuggestedPostSuccess):
                fields["suggested_post_success"]={"price":price_metadata(action.price)}
            elif isinstance(action,types.MessageActionSuggestedPostRefund):
                fields["suggested_post_refund"]={"payer_initiated":bool(action.payer_initiated)}
            if isinstance(action,(types.MessageActionSuggestedPostApproval,types.MessageActionSuggestedPostSuccess,
                                  types.MessageActionSuggestedPostRefund)):
                reply=message.reply_to
                if isinstance(reply,types.MessageReplyHeader) and reply.reply_to_peer_id is None:
                    fields["proposal_message_id"]=reply.reply_to_msg_id
            # No raw service payload: e.g. payment, secure values or WebView data.
            yield row(marked,"service_message",**fields)
