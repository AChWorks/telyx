# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Task-oriented native management over the existing typed Core contracts."""
from pydantic import ValidationError

from .config import TelyxError
from .diagnostic import validation_issues
from .models import ACCOUNT_FILE_MUTATIONS, BOT_ACTOR_METHODS, CORE_METHODS, DURABLE_OPERATIONS, OperatorSessionLogout, Scope
from .operator_values import GuidedValues
from .terminal import Back
from .surface import search_entries


PROFILE = (
    ("Read profile appearance","account_profile_appearance_read"),("Read palette options","profile_color_catalog"),
    ("Read background emoji options","profile_background_emojis"),("Set / reset profile or message palette","account_profile_color_set"),
    ("Set main profile tab","account_profile_tab_set"),("List profile music","account_profile_music_list"),
    ("Inspect source audio message","account_profile_music_source"),("Add / move / remove profile song","account_profile_music_set"),
    ("Read profile","account_profile"),("Edit name / bio","account_profile_update"),
    ("List profile photos / videos","account_profile_photos_list"),
    ("Upload profile photo / video","account_profile_photo_upload"),
    ("Select existing profile photo","account_profile_photo_select"),("Delete exact profile photo","account_profile_photo_delete"),
    ("Extended profile and Premium status","account_extended_profile_read"),
    ("Set / clear birthday","account_birthday_set"),
    ("List emoji statuses","account_emoji_status_list"),("Set / clear emoji status","account_emoji_status_set"),
    ("Eligible personal channels","account_personal_channels_list"),("Set / clear personal channel","account_personal_channel_set"),
    ("Read usernames","account_usernames_read"),("Check username availability","account_username_check"),
    ("Set / clear username","account_username_set"),("Toggle collectible username","account_username_toggle"),
    ("Order usernames","account_username_order"),
    ("Read default quick reaction","account_default_reaction_read"),("Set default quick reaction","account_default_reaction_set"),
    ("Read reaction notifications","account_reaction_notifications_read"),("Change reaction notifications","account_reaction_notifications_set"),
    ("Read notification defaults","account_notification_read"),("Change notification defaults","account_notification_set"),
    ("List notification exceptions","account_notification_exceptions"),
    ("Read account preference","account_preference_read"),("Change account preference","account_preference_set"),
    ("Read current online status","account_status_read"),("Set online / offline status","account_status_set"),
    ("Read media autodownload presets","account_autodownload_read"),("Change media autodownload preset","account_autodownload_set"),
    ("Read media autosave defaults and exceptions","account_autosave_read"),("Change media autosave","account_autosave_set"),
    ("List saved notification sounds","account_ringtones_list"),
    ("Upload notification sound","account_ringtone_upload"),("Remove saved sound","account_ringtone_remove"),
    ("Read entitlement and native limits","account_entitlements_read"),("Read Premium options","account_premium_options"),
    ("Read Stars balance","account_stars_balance"),("Read Stars transactions","account_stars_transactions"),
    ("Read Stars subscriptions","account_stars_subscriptions"),("Read Stars top-up options","account_stars_topup_options"),
    ("Read Premium gift options","account_premium_gift_options"),("Read Star gifts catalog","account_star_gifts_catalog"),
    ("List owned / received Star gifts","account_star_gifts_inventory"),
    ("List native message effects","account_message_effects_list"),
)
CONTACTS = (
    ("Read contact IDs","contacts_ids_read"),("Read accessible contact statuses","contacts_statuses_read"),
    ("Check contact requirements","contact_requirements_read"),
    ("List contacts","contacts_list"),("Add contact by ID","contact_add"),("Remove contact","contact_remove"),
    ("Read private contact note","contact_note_read"),("Set / clear private contact note","contact_note_set"),
    ("Read frequent peer ratings","top_peers_read"),("Enable / disable frequent peer ratings","top_peers_set"),
    ("Reset one frequent peer rating","top_peer_reset"),
    ("Read Close Friends","close_friends_read"),("Set Close Friends","close_friends_set"),
    ("List main / Stories blocklist","block_list"),("Read block status","block_read"),("Block / unblock","block_set"),
)
FOLDERS = (
    ("List folders","folder_list"),("Create / edit folder","folder_set"),("Remove folder","folder_delete"),
    ("Order folders","folder_order"),("Toggle folder tags","folder_tags_set"),
    ("List shared folder invitations","folder_invites_list"),("Retrieve private link by reference","folder_invite_link"),
    ("Export folder invitation","folder_invite_export"),("Edit folder invitation","folder_invite_edit"),
    ("Revoke folder invitation","folder_invite_delete"),("Inspect shared folder invitation","folder_invite_inspect"),
    ("Join shared folder","folder_invite_join"),("Join from another account's invitation reference","folder_invite_join_reference"),
    ("Read available shared-folder updates","folder_updates_read"),("Join selected updates","folder_updates_join"),
    ("Hide folder updates","folder_updates_hide"),("Read suggested peers before leaving","folder_leave_suggestions"),
    ("Leave shared folder","folder_leave"),
    ("List Saved Messages dialogs","saved_dialogs_list"),("Read saved dialog","saved_dialog_read"),
    ("Read saved history","saved_history"),("Search saved messages","saved_search"),
    ("Pin / unpin saved dialog","saved_dialog_pin"),("Order pinned saved dialogs","saved_dialog_order"),
    ("Read saved reaction tags","saved_tags_read"),("Read suggested saved tags","saved_tag_recommendations"),
    ("Set / clear saved tag title","saved_tag_title_set"),("Set / clear tags on saved message","saved_message_tags_set"),
    ("Clear saved copies through message ID","saved_dialog_clear"),
)
SECURITY = (
    ("Read content policy","account_content_policy_read"),("Check pending terms update","account_terms_read"),
    ("Read default paid-reaction privacy","account_paid_reaction_privacy_read"),
    ("Read security status","account_security_read"),("List native sessions / Web Logins / passkeys","account_authorizations_list"),
    ("Change authorization settings","account_authorization_set"),("Revoke exact authorization","account_authorization_revoke"),
    ("Read privacy rules","account_privacy_read"),("Set privacy rules","account_privacy_set"),
    ("Read global privacy","account_global_privacy_read"),("Change global privacy","account_global_privacy_set"),
)
BUSINESS = (
    ("Read Business profile","business_profile_read"),("Set / clear opening hours","business_hours_set"),
    ("Set / clear location","business_location_set"),("Set / clear introduction","business_intro_set"),
    ("Set / disable greeting","business_greeting_set"),("Set / disable away message","business_away_set"),
    ("Connected Business bots","business_connected_bots_list"),
    ("Connect / configure / disconnect Business bot","business_connection_set"),
    ("Read private chat Business bot state","business_peer_read"),
    ("Pause / resume / disable chat Business bot","business_peer_set"),
    ("List Quick Replies","quick_reply_list"),("Read Quick Reply templates","quick_reply_read"),
    ("Create / append text template","quick_reply_append"),
    ("Append contact / location template","quick_reply_append_payload"),
    ("Append file template","quick_reply_append_media"),("Replace template file / caption","quick_reply_edit_media"),
    ("Edit template text","quick_reply_edit"),
    ("Rename shortcut","quick_reply_rename"),("Order shortcuts","quick_reply_order"),
    ("Delete selected templates","quick_reply_delete_messages"),("Delete shortcut","quick_reply_delete"),
    ("List Business chat links","business_chat_links_list"),("Retrieve owned Business chat link","business_chat_link_read"),
    ("Create Business chat link","business_chat_link_create"),("Edit Business chat link","business_chat_link_edit"),
    ("Delete Business chat link","business_chat_link_delete"),
)
CHAT_SETTINGS = (
    ("Inspect chat","chat_inspect"),("Change chat setting","chat_configure"),("Configure available reactions","chat_reactions_set"),
    ("Convert chat","chat_convert"),("Read linked chats","chat_links"),("Set / clear discussion link","chat_discussion_set"),
    ("Read chat appearance","chat_profile_appearance_read"),("Set / reset chat palette","chat_profile_color_set"),
    ("Set main profile tab","chat_profile_tab_set"),
    ("Read chat usernames","chat_usernames_read"),("Check username","chat_username_check"),
    ("Activate / deactivate collectible username","chat_username_toggle"),("Reorder usernames","chat_username_order"),
    ("Read current chat photo","chat_photo_read"),("Read photo history","chat_photo_history"),
    ("Upload chat photo / video","chat_photo_upload"),("Select historical chat photo","chat_photo_select"),
    ("Clear current chat photo","chat_photo_clear"),
    ("Read channel direct-message settings","chat_direct_messages_read"),("Configure channel direct messages","chat_direct_messages_set"),
)
PARTICIPANTS = (
    ("List participants / administrators","participant_list"),("Read member and rights","participant_read"),
    ("Set / remove administrator","participant_admin_set"),("Invite participant","participant_invite"),
    ("Remove participant","participant_remove"),("Set / lift restrictions","participant_restrictions_set"),
    ("Pending join requests","participant_request_list"),("Approve / decline request","participant_request_decide"),
)
INVITATIONS = (
    ("List administrators with invitations","invite_admin_owners"),("List invitations","invite_admin_list"),
    ("Read invitation importers","invite_admin_importers"),("Retrieve private link by reference","invite_admin_link"),
    ("Create invitation","invite_admin_create"),("Edit invitation","invite_admin_edit"),
    ("Revoke invitation","invite_admin_revoke"),("Delete revoked invitation","invite_admin_delete"),
    ("Clear revoked invitations","invite_admin_clear_revoked"),
)
COMMUNITY = (
    ("Inspect Community","community_inspect"),("Create Community","community_create"),
    ("Change Community setting","community_configure"),("Expand / collapse Community","community_collapsed_set"),
    ("Read current Community photo","chat_photo_read"),("Upload Community photo / video","chat_photo_upload"),
    ("Clear current Community photo","chat_photo_clear"),
    ("Read link requests","community_link_requests"),("Set linked peer state","community_link_set"),
    ("Approve / decline link request","community_request_decide"),("Decide all pending requests","community_requests_decide"),
    ("Read participant joined chats","community_participant_chats"),("Ban / unban Community participant","community_participant_ban_set"),
)
TOPICS = (
    ("List forum topics","topic_list"),("Read topic","topic_read"),("Create topic","topic_create"),
    ("Edit / close / hide topic","topic_edit"),("Pin / unpin topic","topic_pin"),("Delete topic","topic_delete"),
    ("List direct-message threads","monoforum_list"),("Read user thread","monoforum_read"),
    ("Read user-thread history","monoforum_history"),("Mark user thread read","monoforum_read_history"),
    ("Set / clear user-thread draft","monoforum_draft_set"),("Mark / unmark user thread unread","monoforum_unread_set"),
)
INTERACTIONS = (
    ("Check native story publication eligibility","story_can_send"),
    ("List active stories","story_active_list"),("List owned archived stories","story_archive_list"),
    ("List profile-pinned stories","story_pinned_list"),("Read exact story","story_read"),
    ("Read story views and reactions","story_views_read"),("List story viewers / channel reactions","story_interactions_list"),
    ("Download story media to artifact","story_download_artifact"),
    ("Publish photo / video story","story_send"),("Edit story caption / audience","story_edit"),
    ("Replace story media","story_edit_media"),("Pin / unpin story","story_pin_set"),
    ("Delete exact story","story_delete"),("Mark stories read through exact ID","story_mark_read"),
    ("Record an explicitly viewed story","story_record_view"),
    ("Query inline bot for selected chat","inline_query_read"),
    ("Send retained inline result","inline_result_send"),
    ("Start bot with deep-link parameter","bot_start"),("Share selected peers with request button","bot_share_peers"),
    ("Read exact message state","message_interaction_read"),("Set / clear reactions","message_reactions_set"),
    ("Pin / unpin message","message_pin_set"),
    ("Update live location","live_location_edit"),
    ("Stop live location","live_location_stop"),
    ("Create poll / quiz","poll_create"),("Vote / retract vote","poll_vote"),
    ("Close poll","poll_close"),("List scheduled messages","scheduled_list"),("Schedule message","scheduled_create"),
    ("Schedule file","scheduled_create_media"),("Schedule native payload","scheduled_create_payload"),
    ("Edit scheduled message","scheduled_edit"),("Replace scheduled file","scheduled_edit_media"),
    ("Replace scheduled payload","scheduled_edit_payload"),
    ("Cancel scheduled message","scheduled_cancel"),("Send scheduled message now","scheduled_send"),
    ("Read available Send As identities","chat_send_as_read"),("Set stored Send As default (entire chat)","chat_send_as_set"),
    ("Send Quick Reply to private peer (entire chat)","quick_reply_send"),
    ("Read suggested post","suggested_post_read"),
    ("Propose free channel post / counterproposal","suggested_post_propose_free"),
    ("Propose free file post / counterproposal","suggested_post_propose_media_free"),
    ("Propose free native payload post","suggested_post_propose_payload_free"),
    ("Approve / reject free suggested post","suggested_post_decide_free"),
    ("Send text with native delivery options","send"),
    ("Edit text and link preview","edit_message"),
    ("Send file with native delivery options","send_media"),
    ("Send album with native delivery options","send_album"),
    ("Send payload with native delivery options","send_payload"),
    ("Read message receipts","message_read_receipts"),
    ("Read paid-message Stars revenue","paid_message_revenue_read"),
    ("Delete exact messages as administrator","message_moderate_delete"),
)
DIALOG = (
    ("Read peer settings and private privacy","dialog_peer_settings_read"),
    ("Change private translation popup / TTL","dialog_private_configure"),
    ("Dismiss report / contact action bar","dialog_contact_bar_dismiss"),
    ("Read dialog state","dialog_read"),("Archive / pin / unread / notifications","dialog_configure"),
    ("Set / clear draft","dialog_draft_set"),("Mark history read","dialog_read_history"),
    ("Mark unread mentions / reactions / poll votes read","dialog_alerts_read"),
)
TOPIC_DIALOG = (
    ("Read topic state","topic_read"),("Change topic notifications","topic_notifications_set"),
    ("Set / clear topic draft","topic_draft_set"),("Mark topic history read","topic_read_history"),
    ("Mark topic mentions / reactions / poll votes read","topic_alerts_read"),
)

THREAD_DIALOG = (
    ("Read user thread","monoforum_read"),("Set / clear user-thread draft","monoforum_draft_set"),
    ("Mark / unmark user thread unread","monoforum_unread_set"),("Mark user thread history read","monoforum_read_history"),
    ("Mark thread reactions read","monoforum_reactions_read"),
)


# Explicit effect descriptions for consequential operations; ordinary guided
# mutations have one submit step, not a new delegated-API approval boundary.
BOT_ACTOR = (
    ("Verify acting bot","bot_actor_identity"),
    ("Read bot Stars balance","bot_actor_stars_balance"),
    ("List bot Stars transactions","bot_actor_stars_transactions"),
    ("Inspect captured paid-media purchase","bot_actor_paid_media_purchase_read"),
    ("Read destination chat","bot_actor_chat_read"),
    ("Read chat member rights","bot_actor_member_read"),
    ("Read pending updates (no acknowledgement)","bot_actor_updates_peek"),
    ("Capture pending updates in Journal","bot_actor_updates_capture"),
    ("Acknowledge captured queue prefix","bot_actor_updates_ack"),
    ("Send as bot / Business bot","bot_actor_send"),
    ("Send reply keyboard / removal / ForceReply","bot_actor_send_reply_markup"),
    ("Send native payload as bot","bot_actor_send_payload"),
    ("Update bot live location","bot_actor_live_location_edit"),
    ("Stop bot live location","bot_actor_live_location_stop"),
    ("Send media as bot","bot_actor_send_media"),
    ("Send media album as bot","bot_actor_send_album"),
    ("Send priced photo / video","bot_actor_paid_media_send"),
    ("Replace exact message media","bot_actor_edit_media"),
    ("Edit exact bot message","bot_actor_edit"),
    ("Delete exact bot message","bot_actor_delete"),
    ("Forward / copy bot messages","bot_actor_transfer"),
    ("Edit exact message caption","bot_actor_caption_set"),
    ("Replace / clear inline keyboard","bot_actor_keyboard_set"),
    ("Send native poll / quiz","bot_actor_poll_send"),
    ("Close native poll","bot_actor_poll_stop"),
    ("Pin / unpin bot message","bot_actor_pin_set"),
    ("Set / clear bot reactions","bot_actor_reaction_set"),
    ("Send native chat action","bot_actor_chat_action"),
    ("Mark Business message read","bot_actor_business_message_read"),
    ("Delete verified Business message","bot_actor_business_message_delete"),
    ("Answer observed inline query","bot_actor_inline_answer"),
    ("Answer captured guest query","bot_actor_guest_answer"),
    ("Edit observed inline message","bot_actor_inline_edit"),
    ("Send native rich message","bot_actor_rich_send"),
    ("Edit native rich message","bot_actor_rich_edit"),
    ("Send temporary generation draft","bot_actor_draft_send"),
    ("Send HTML widget","bot_actor_widget_send"),
    ("Send shared widget","bot_actor_shared_widget_send"),
    ("Answer observed widget query","bot_actor_widget_answer"),
    ("Edit message widget data","bot_actor_widget_edit"),
    ("Edit shared widget public data","bot_actor_shared_widget_edit"),
    ("Edit observed inline widget","bot_actor_inline_widget_edit"),
    ("Send private ephemeral message","bot_actor_ephemeral_send"),
    ("Edit ephemeral message","bot_actor_ephemeral_edit"),
    ("Delete ephemeral message","bot_actor_ephemeral_delete"),
    ("Answer ephemeral callback","bot_actor_ephemeral_callback"),
    ("Send native live photo","bot_actor_live_photo_send"),
    ("Replace message with live photo","bot_actor_live_photo_edit"),
    ("Close / reopen / delete / unpin topic","bot_actor_topic_action"),
    ("Create bot forum topic","bot_actor_topic_create"),
    ("Edit bot forum topic","bot_actor_topic_edit"),
    ("Answer observed inline callback","bot_actor_inline_callback"),
    ("Answer observed callback","bot_actor_answer_callback"),
    ("Read Business connection","bot_actor_business_read"),
    ("Approve / decline exact join request","bot_actor_join_request_decide"),
    ("Resolve captured guard join query","bot_actor_join_query_answer"),
    ("Present join-query Mini App","bot_actor_join_query_webapp"),
    ("Set member administrator rights","bot_actor_member_admin_set"),
    ("Set member native permissions","bot_actor_member_permissions_set"),
    ("Ban / unban exact member","bot_actor_member_ban_set"),
    ("Set / clear tag or admin title","bot_actor_member_label_set"),
    ("Set default chat permissions","bot_actor_chat_permissions_set"),
    ("Read managed bot access","managed_bot_access_read"),
    ("Set managed bot access","managed_bot_access_set"),
)

CONSEQUENCES = {
    "story_send":"Publish a real photo/video story as the selected owner, with the explicit audience and expiry.",
    "story_delete":"Permanently delete the selected story from the selected owner.",
    "story_mark_read":"Advance Telegram's story read pointer through the selected active story.",
    "story_record_view":"Record a native view of the exact story after viewing; do not use as a passive read.",
    "bot_actor_updates_ack":"Acknowledge this exact captured queue prefix in Telegram. Captured Journal events remain. Use only when you own polling.",
    "bot_actor_delete":"Delete the selected native Bot API message in the specified chat.",
    "bot_actor_paid_media_send":"Send real paid media to the selected chat at the explicit Stars price. Acknowledgement does not confirm purchase or settlement.",
    "bot_actor_ephemeral_delete":"Delete the selected native ephemeral message for its exact chat and receiver.",
    "bot_actor_topic_action":"Apply the selected native topic action; Delete removes the selected topic and its messages.",
    "bot_actor_business_message_delete":"Delete the exact Business message, bound to the selected chat by retained native evidence.",
    "bot_actor_transfer":"Deliver selected source messages to the explicit destination as the acting bot.",
    "bot_actor_poll_stop":"Close the selected native poll.",
    "managed_bot_access_set":"Replace the managed bot access settings with the explicitly selected values.",
    "saved_dialog_clear":"Delete saved copies only, through the selected or observed latest ID; original chat messages are not deleted.",
    "saved_message_tags_set":"Replace the tag selection on the exact saved message; ordinary legacy reactions are not implicitly cleared.",
    "top_peers_set":"Change native frequent-peer ratings. Disabling may discard prior ratings.",
    "top_peer_reset":"Reset the selected peer rating in the exact native category.",
    "contact_note_set":"Replace or clear the selected contact private note.",
    "dialog_private_configure":"Change only the selected private dialog setting; TTL may automatically expire future messages.",
    "dialog_contact_bar_dismiss":"Dismiss the report/contact action bar; no report, block, add or phone sharing. Telegram may not offer restoration.",
    "account_authorization_revoke":"Revoke the selected remote authorization.",
    "account_profile_color_set":"Replace the selected palette and pattern; a custom profile palette can replace a collectible emoji status.",
    "chat_profile_color_set":"Replace the selected chat palette and pattern; a custom profile palette can replace a collectible emoji status.",
    "account_profile_music_set":"Save, reorder or remove a song on the profile; original messages remain. Profile viewers may see saved songs according to privacy settings.",
    "account_profile_photo_delete":"Permanently delete the selected own profile photo or video.",
    "account_profile_photo_upload":"Set the selected file as the current or fallback own profile photo.",
    "account_ringtone_remove":"Remove the selected saved notification sound.",
    "chat_convert":"Convert the selected chat; Telegram may not support reversal.",
    "topic_delete":"Delete this exact topic and its history.",
    "folder_leave":"Leave the selected folder and explicitly selected chats.",
    "community_link_set":"Change the selected Community link state.",
    "community_requests_decide":"Decide all current pending Community link requests.",
    "invite_admin_clear_revoked":"Clear revoked invitations of the selected administrator.",
    "account_emoji_status_set":"Set the status; collectible status can replace profile palette/pattern.",
    "business_greeting_set":"Replace or disable the automatic greeting for the selected recipients.",
    "business_away_set":"Replace or disable the automatic away message for the selected recipients.",
    "business_connection_set":"Replace the selected bot's native rights and recipients or disconnect it. Telegram may replace the previous connection.",
    "business_peer_set":"Apply the requested connection state to the selected private chat.",
    "suggested_post_decide_free":"Approval can publish or schedule the proposed content in the connected channel.",
}


# Boundaries refer to the existing ordered action catalog; no second list
# of callable methods or contracts is maintained.
TASK_SECTIONS = (
    (PROFILE, (
        ("account_profile_appearance_read", "Appearance & profile media"),
        ("account_extended_profile_read", "Identity & public profile"),
        ("account_default_reaction_read", "Reactions & notifications"),
        ("account_preference_read", "Preferences & media"),
        ("account_entitlements_read", "Premium, Stars & gifts"),
    )),
    (INTERACTIONS, (
        ("story_can_send", "Stories"),
        ("inline_query_read", "Bots & inline interactions"),
        ("message_interaction_read", "Message actions & location"),
        ("poll_create", "Polls & quizzes"),
        ("scheduled_list", "Scheduled messages"),
        ("chat_send_as_read", "Send As & Quick Replies"),
        ("suggested_post_read", "Suggested channel posts"),
        ("send", "Send, edit & receipts"),
        ("paid_message_revenue_read", "Revenue & moderation"),
    )),
    (BOT_ACTOR, (
        ("bot_actor_identity", "Identity & access"),
        ("bot_actor_stars_balance", "Stars & commerce"),
        ("bot_actor_chat_read", "Identity & access"),
        ("bot_actor_updates_peek", "Updates & queue"),
        ("bot_actor_send", "Send & edit messages"),
        ("bot_actor_paid_media_send", "Stars & commerce"),
        ("bot_actor_edit_media", "Send & edit messages"),
        ("bot_actor_poll_send", "Polls & chat actions"),
        ("bot_actor_business_message_read", "Business operations"),
        ("bot_actor_inline_answer", "Queries & callbacks"),
        ("bot_actor_rich_send", "Rich content, widgets & drafts"),
        ("bot_actor_ephemeral_send", "Ephemeral messages & live photos"),
        ("bot_actor_topic_action", "Forum topics & moderation"),
        ("bot_actor_inline_callback", "Queries & callbacks"),
        ("bot_actor_business_read", "Business operations"),
        ("bot_actor_join_request_decide", "Forum topics & moderation"),
        ("managed_bot_access_read", "Identity & access"),
    )),
)


def task_sections(entries):
    boundaries = next((starts for catalog, starts in TASK_SECTIONS if entries is catalog), ())
    if not boundaries:
        return ()
    starts = dict(boundaries)
    sections = {}
    section = None
    for entry in entries:
        section = starts.get(entry[1], section)
        sections.setdefault(section, []).append(entry)
    return tuple((name, tuple(actions)) for name, actions in sections.items())


class TaskMenu:
    def __init__(self, op):
        self.op,self.t=op,op.terminal

    @staticmethod
    def scope_label(scope):
        return " / ".join(str(scope[key]) for key in ("network","account","target") if key in scope)

    def heading(self,title,scope,*,include_topic=True):
        scope=scope() if callable(scope) else scope
        self.t.clear()
        self.t.context = self.scope_label(scope) if scope else ""
        if scope:
            context=self.op.topic_arguments(scope) if include_topic else {}
            if context:
                key=next(iter(context))
                self.t.context += " | " + ("Topic #" if key=="topic_id" else "User thread #")+str(context[key])
        compact = self.t.fullscreen and (self.t.size().lines <= 14 or self.t.width <= 42)
        heading = title if compact else "Telyx | " + title
        header = [(heading, "title")] + ([(self.t.context, "muted")] if self.t.context else [])
        # A long scope is handled by the same paged menu/guide, not
        # written beyond the viewport before the menu can budget it.
        if not self.t.fullscreen or sum(self.t.height(line) for line, _ in header) + 1 <= self.t.size().lines:
            for line, role in header:
                self.t.line(line, role)

    def group(self,title,scope,entries):
        def find(query):
            return search_entries(query, (
                (index, action if isinstance(action, str) else label,
                 CORE_METHODS[action].description if isinstance(action, str) else label,
                 isinstance(action, str) and CORE_METHODS[action].effect == "read",
                 label if isinstance(action, str) else "")
                for index, (label, action) in enumerate(entries)))
        sections = task_sections(entries)
        searchable = any(isinstance(action, str) for _, action in entries)
        while True:
            self.heading(title,scope)
            current=scope() if callable(scope) else scope
            prompt=title
            try:
                if sections:
                    choice = self.t.choice(
                        [name for name, _ in sections], prompt=prompt,
                        redraw=lambda:self.heading(title,scope),
                        search=find, search_labels=[label for label, _ in entries])
                    if choice < len(sections):
                        name, actions = sections[choice]
                        self.group(name, scope, actions)
                        continue
                    choice -= len(sections)
                else:
                    choice=self.t.choice([label for label,_ in entries],
                        prompt=prompt,redraw=lambda:self.heading(title,scope),
                        search=find if searchable else None)
            except Back:
                return
            label,action=entries[choice]
            try:
                if isinstance(action,str):
                    self.execute(action,current,label=label,select_created=action=="community_create")
                else:
                    action()
            except Back:
                continue
            except TelyxError as exc:
                self.op.report({"ok":False,"error":exc.details},label)
            except KeyboardInterrupt:
                self.op.notice=("Wait cancelled. Check the previous operation before retrying.","warning")

    def logout_current_session(self,scope):
        op,t=self.op,self.t
        scope={key:scope[key] for key in ("network","account")}
        result=op.call("account_authorizations_list",{**scope,"kind":"session"})
        if not result.get("ok"):
            op.report(result,"Current session unavailable")
            return
        snapshot=result.get("result")
        if not isinstance(snapshot,dict) or snapshot.get("kind")!="session" or snapshot.get("complete") is not True or snapshot.get("basis")!="native_authorizations":
            raise TelyxError("authorization_current_session_unconfirmed")
        rows=snapshot.get("authorizations")
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            raise TelyxError("authorization_current_session_unconfirmed")
        current=[row for row in rows if row.get("current") is True]
        if len(current)!=1:
            raise TelyxError("authorization_current_session_unconfirmed")
        row=current[0]
        try:
            preview=OperatorSessionLogout.model_validate({**scope,"authorization_ref":row.get("authorization_ref"),"operation_id":"preview"})
        except ValidationError as exc:
            raise TelyxError("authorization_current_session_unconfirmed") from exc
        # Preview uses the exact provider readback, not an editable selector.
        # The private Core rechecks the same reference before submission.
        lines=[("Current Telyx device | "+self.scope_label(scope),"title")]
        for key,label in (("device_model","Device"),("platform","Platform"),("system_version","System"),
                          ("app_name","Application"),("app_version","Version"),("date_active","Last active")):
            if row.get(key) is not None:
                lines.append(label+": "+str(row[key]))
        lines.extend([("",None),("Telegram authorization for this session will end.","warning"),
                      "The local session file, registry, access grants and history are retained.",
                      "Before reuse, enroll or replace the session with verified identity of the same actor."])
        if not t.show("Log out current Telyx session",lines):
            return
        t.clear()
        if t.choice(["Log out current session","Cancel"],
                    prompt="End Telegram authorization | "+self.scope_label(scope))==0:
            return op.perform("operator_session_logout",{"authorization_ref":preview.authorization_ref},scope=scope)

    def execute(self,method,scope,label=None,*,initial=None,select_created=False):
        op,t=self.op,self.t
        spec=CORE_METHODS[method]
        model=spec.model
        # Scope is supplied by the selected workflow, not an editable field.
        scope={key:scope[key] for key in ("network","account",*(("target",) if issubclass(model,Scope) else ()))}
        self.heading(label or method.replace("_"," ").capitalize(),scope,include_topic=method not in BOT_ACTOR_METHODS)
        schema=model.model_json_schema()
        names=[key for key in schema["properties"] if key not in ("network","account","target","operation_id")]
        context=op.topic_arguments(scope) if "target" in scope and method not in BOT_ACTOR_METHODS else {}
        guidance=[]
        if method in BOT_ACTOR_METHODS:
            guidance.append(("The selected target is the acting bot. Chat and message IDs belong to the Bot API actor.", "muted"))
        if context and not set(context)&set(names):
            guidance.append(("This operation applies to the entire selected peer, not just the active conversation.","muted"))
        seed=dict(initial or {})
        for key,value in context.items():
            if key in names:
                seed.setdefault(key,value)
                # A selected topic and user thread are mutually exclusive.
                other="thread_peer_id" if key=="topic_id" else "topic_id"
                if other in names:
                    names.remove(other)
        if "source_target" in names or "source_account" in names:
            op.snapshot()
            source_account=scope["account"]
            if "source_account" in names:
                candidates=[a for a,v in op.registry["accounts"].items() if v["network"]==scope["network"]]
                source_account=candidates[t.choice(candidates,prompt="Source account on "+scope["network"])]
                seed["source_account"]=source_account
            if "source_target" in names:
                targets=list(op.registry["accounts"][source_account]["targets"])
                seed["source_target"]=targets[t.choice(targets,prompt="Select source peer")]
        guidance.append((spec.description, "muted"))
        if t.fullscreen and not t.lines_written:
            t.diagnostic("Task guidance", [(label or method, "title"), *guidance])
        else:
            t.guidance("Task guidance", guidance)
        # Account-owned templates can use a previously staged artifact from
        # an explicitly selected source. Do not silently stage against a
        # different active account/peer while editing an account-level task.
        editor=GuidedValues(t,schema,artifact=None if method in ACCOUNT_FILE_MUTATIONS or "target" not in scope
                           else lambda path, draft:op.stage_guided_artifact(path,draft,method=method,scope=scope))
        # Keep the exact model validator and scope. Validation failure returns
        # to the same draft; a real operation ID is allocated only on Apply.
        mutating=method in DURABLE_OPERATIONS
        def validate(args):
            try:
                model.model_validate({**scope,**args,**({"operation_id":"operator-preview"} if mutating else {})})
            except ValidationError as exc:
                raise TelyxError("invalid_request",issues=validation_issues(exc,model)) from None
        args=editor.fields(names,set(schema.get("required",[])),initial=seed,
                           title="Optional fields",validate=validate)
        if mutating:
            preview=[]
            consequence=CONSEQUENCES.get(method)
            if consequence:
                preview.append((consequence,"warning"))
            if method=="bot_actor_paid_media_send":
                # The actor scope is not the destination. Show the actual
                # selected price and route before the existing confirmation.
                preview.append((f"Destination chat ID: {args['chat_id']} | Price: {args['star_count']} Stars | Media items: {len(args['media'])}", "warning"))
                if args.get("direct_messages_topic_id") is not None:
                    preview.append((f"Direct messages topic ID: {args['direct_messages_topic_id']}", "muted"))
                if args.get("business_connection_id") is not None:
                    preview.append((f"Business connection ID: {args['business_connection_id']}", "muted"))
            context=(f" | Topic #{args['topic_id']}" if args.get("topic_id") is not None else
                     f" | User thread #{args['thread_peer_id']}" if args.get("thread_peer_id") is not None else "")
            t.context = self.scope_label(scope) + context
            if not t.confirm(f"{label or method} | {t.context}",preview):
                return None
            result=op.perform(method,args,scope=scope)
        else:
            result=op.call(method,{**scope,**args})
            op.report(result,label or method)
        if select_created and result and result.get("ok"):
            value=result.get("result",{})
            mid=value.get("marked_id")
            if type(mid) is int and t.choice(["Select newly created peer","Return"])==0:
                account={k:scope[k] for k in ("network","account")}
                selected=op.call("peer_associate",{**account,"marked_id":mid})
                if selected.get("ok"):
                    op.scope={**account,"target":selected["result"]["target"]}
                    op.topic_context=None
                    op.active_account=account["account"]
                    op.snapshot()
                op.report(selected,"Select created peer")
        return result
