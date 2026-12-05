# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native update projection, actual journal routing and replay of observations."""
import asyncio
import unittest
from datetime import datetime,timezone
from hashlib import sha256
from unittest.mock import AsyncMock,Mock,patch

from telethon import types

from telyx.config import AccountAccess
from telyx.core import Core
from telyx.peers import peer_id
from telyx.store import encode
from fixture_peers import ContextFixture,NativeContextSession,HUMAN,GROUP,CHANNEL,SUPERGROUP,native_message
from fixture_chats import ACCOUNT,PHOTO

NOW=datetime(2026,12,3,tzinfo=timezone.utc)
CID=peer_id(CHANNEL)
GID=peer_id(GROUP)
SID=peer_id(SUPERGROUP)


class NativeUpdateTests(ContextFixture, unittest.IsolatedAsyncioTestCase):

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    async def account(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    async def establish(self,*aliases):
        self.grant()
        self.client.is_connected=Mock(return_value=True)
        for alias in aliases:
            r=await self.call(alias,"checkpoint")
            self.assertTrue(r["ok"],r)

    async def emit(self,update):
        bytes(update)
        await self.session._observe_raw(self.client,update)

    async def peer_events(self,alias,**args):
        r=await self.call(alias,"events",**args)
        self.assertTrue(r["ok"],r)
        return r["result"]

    async def test_ephemeral_update_routing_separate_ids_and_receiver(self):
        await self.establish("supergroup")
        peer=types.PeerChannel(SUPERGROUP.id)
        msg=types.EphemeralMessage(4,types.PeerUser(HUMAN.id),101,NOW,"private fixture",
                                   peer_id=peer,top_msg_id=7)
        await self.emit(types.UpdateNewEphemeralMessage(msg))
        msg.message="changed"
        await self.emit(types.UpdateEditEphemeralMessage(msg))
        await self.emit(types.UpdateDeleteEphemeralMessages(peer,[4]))
        rows=await self.peer_events("supergroup")
        self.assertEqual([row["kind"] for row in rows],["ephemeral_message_new","ephemeral_message_edit","ephemeral_messages_deleted"])
        self.assertEqual(rows[0]["ephemeral_message_id"],4)
        self.assertEqual(rows[0]["receiver_user_id"],101)
        self.assertFalse(rows[0]["persistent_message"])
        self.assertNotIn("private fixture",str(rows))
        self.assertNotEqual(rows[0]["text_sha256"],rows[1]["text_sha256"])
        self.assertEqual(rows[2]["ephemeral_message_ids"],[4])

    async def test_live_draft_observations_keep_exact_id_digest_and_scope(self):
        await self.establish("human","supergroup")
        mid=2**60+3  # TL long, not an imprecise JSON number.
        initial="fixture-private-live-text"
        edited="fixture-private-live-edited"
        rich=types.RichMessage([types.PageBlockParagraph(types.TextPlain("fixture-private-live-rich"))],[],[])
        for text,keep in ((initial,False),(edited,True)):
            action=types.SendMessageTextDraftAction(types.TextWithEntities(text,[]),
                       can_stop=True,keep_on_stop=keep,random_id=mid)
            await self.emit(types.UpdateUserTyping(HUMAN.id,action,top_msg_id=7))
        await self.emit(types.UpdateUserTyping(HUMAN.id,types.SendMessageRichMessageDraftAction(
            rich,can_stop=True,random_id=mid),top_msg_id=7))
        await self.emit(types.UpdateUserTyping(HUMAN.id,types.SendMessageStopDraftAction(random_id=mid),top_msg_id=7))
        await self.emit(types.UpdateUserTyping(HUMAN.id,types.SendMessageTypingAction()))
        await self.emit(types.UpdateDraftMessage(types.PeerUser(HUMAN.id),types.DraftMessage("fixture-private-cloud",NOW)))
        rows=await self.peer_events("human")
        self.assertEqual([r["kind"] for r in rows],["typing"]*5+["draft_changed"])
        self.assertTrue(all(r["native_draft_id"]==str(mid) and r["persistent_message"] is False
                            and r["participant_id"]==HUMAN.id and r["topic_id"]==7 for r in rows[:4]))
        self.assertEqual([r["text_sha256"] for r in rows[:2]],
                         [sha256(t.encode()).hexdigest() for t in (initial,edited)])
        self.assertEqual([r["keep_on_stop"] for r in rows[:3]],[False,True,False])
        self.assertTrue(all(r["can_stop"] for r in rows[:3]))
        self.assertEqual(rows[2]["native_rich_content"]["blocks_sha256"],
                         [sha256(bytes(rich.blocks[0])).hexdigest()])
        self.assertEqual(rows[3]["action"],"SendMessageStopDraftAction")
        self.assertNotIn("text_sha256",rows[3])
        self.assertNotIn("native_rich_content",rows[3])
        self.assertNotIn("can_stop",rows[3])
        self.assertNotIn("native_draft_id",rows[4])
        self.assertNotIn("native_draft_id",rows[5])
        self.assertTrue(rows[5]["has_draft"])
        journal=str(self.core.journal.db.execute("SELECT payload FROM events").fetchall())
        for value in (initial,edited,"fixture-private-live-rich","fixture-private-cloud"):
            self.assertNotIn(value,journal)
        self.assertEqual(await self.peer_events("supergroup"),[])
        # The existing participant grant also applies to enriched typing evidence.
        await self.emit(types.UpdateChannelUserTyping(SUPERGROUP.id,types.PeerUser(HUMAN.id),
            types.SendMessageTextDraftAction(types.TextWithEntities(initial,[]),random_id=mid),top_msg_id=8))
        self.grant("custom_access",methods=["events"],peer_ids=[SID])
        self.assertEqual(await self.peer_events("supergroup"),[])

    async def test_participant_namespaces_exact_routing_and_private_invites_not_retained(self):
        await self.establish("group","channel","supergroup")
        invite=types.ChatInviteExported("https://t.me/+fixture-private-invite",101,NOW)
        u=types.UpdateChannelParticipant(CHANNEL.id,NOW,101,HUMAN.id,7,
            prev_participant=types.ChannelParticipant(HUMAN.id,NOW),
            new_participant=types.ChannelParticipantAdmin(HUMAN.id,101,NOW,
                  types.ChatAdminRights(ban_users=True),can_edit=True),invite=invite)
        await self.emit(u)
        await self.emit(types.UpdateChatParticipantAdd(GROUP.id,HUMAN.id,101,NOW,4))
        channel=await self.peer_events("channel")
        group=await self.peer_events("group")
        self.assertEqual(len(channel),1)
        self.assertEqual(len(group),1)
        self.assertEqual(await self.peer_events("supergroup"),[])
        self.assertEqual(channel[0]["marked_id"],CID)
        self.assertEqual(group[0]["marked_id"],GID)
        self.assertEqual(channel[0]["previous"]["state"],"member")
        self.assertEqual(channel[0]["current"]["state"],"admin")
        self.assertTrue(channel[0]["current"]["admin_rights"]["ban_users"])
        self.assertEqual(channel[0]["native_cursor"]["qts"],7)
        self.assertTrue(channel[0]["invitation_present"])
        self.assertTrue(group[0]["membership_added"])
        self.assertNotIn("fixture-private-invite",str(self.core.journal.db.execute("SELECT payload FROM events").fetchall()))

    async def test_dialog_topic_read_notification_draft_and_interaction_events(self):
        await self.establish("supergroup")
        peer=types.PeerChannel(SUPERGROUP.id)
        await self.emit(types.UpdateReadChannelDiscussionInbox(SUPERGROUP.id,8,17))
        await self.emit(types.UpdateReadChannelOutbox(SUPERGROUP.id,18))
        await self.emit(types.UpdateNotifySettings(types.NotifyForumTopic(peer,8),
                           types.PeerNotifySettings(silent=True,other_sound=types.NotificationSoundDefault())))
        await self.emit(types.UpdateDraftMessage(peer,types.DraftMessage("fixture-private-draft",NOW),top_msg_id=8))
        await self.emit(types.UpdateMessageReactions(peer,19,types.MessageReactions([
            types.ReactionCount(types.ReactionEmoji("x"),2,chosen_order=0),
            types.ReactionCount(types.ReactionCustomEmoji(100),3),
            types.ReactionCount(types.ReactionPaid(),4)],min=True),top_msg_id=8))
        await self.emit(types.UpdateMessagePoll(21,types.PollResults(results=[
            types.PollAnswerVoters(b"native-answer",chosen=True,voters=3,recent_voters=[])],total_voters=3),peer=peer,msg_id=20))
        await self.emit(types.UpdateMessagePoll(22,types.PollResults(total_voters=7),peer=peer,msg_id=21))
        await self.emit(types.UpdateChannelUserTyping(SUPERGROUP.id,types.PeerUser(HUMAN.id),types.SendMessageTypingAction(),top_msg_id=8))
        await self.emit(types.UpdatePendingJoinRequests(peer,2,[HUMAN.id]))
        await self.emit(types.UpdateDialogPinned(types.DialogPeer(peer),pinned=True))
        await self.emit(types.UpdateFolderPeers([types.FolderPeer(peer,1)],pts=20,pts_count=1))
        rows=await self.peer_events("supergroup")
        self.assertEqual([row["kind"] for row in rows],["history_read","history_read","notification_settings",
            "draft_changed","message_reactions","message_poll","message_poll","typing","join_requests","dialog_pin","dialog_folder"])
        self.assertEqual(rows[0]["topic_id"],8)
        self.assertEqual(rows[0]["max_id"],17)
        self.assertEqual(rows[1]["direction"],"outbox")
        self.assertTrue(rows[2]["notifications"]["silent"])
        self.assertTrue(rows[3]["has_draft"])
        self.assertNotIn("fixture-private-draft",str(rows))
        self.assertFalse(rows[4]["complete"])
        self.assertEqual([item["kind"] for item in rows[4]["reactions"]],["emoji","custom_emoji","paid"])
        self.assertTrue(rows[5]["complete"])
        self.assertNotIn("native-answer",str(rows[5]))
        self.assertFalse(rows[6]["complete"])
        self.assertEqual(rows[7]["participant_id"],HUMAN.id)
        self.assertEqual(rows[8]["pending_count"],2)
        self.assertTrue(rows[9]["pinned"])
        self.assertEqual(rows[10]["folder_id"],1)
        # A peerless poll is not guessed from another chat's poll identifier.
        await self.emit(types.UpdateMessagePoll(21,types.PollResults(total_voters=2)))
        self.assertEqual(await self.peer_events("supergroup"),rows)

    async def test_account_updates_isolated_from_peer_history_and_no_raw_security_data(self):
        await self.establish("human","saved")
        r=await self.account("account_checkpoint")
        self.assertTrue(r["ok"],r)
        cursor=r["result"]["cursor"]
        await self.emit(types.UpdateNewAuthorization(987654321,unconfirmed=True,date=NOW,
                        device="private-device",location="private-location"))
        await self.emit(types.UpdatePrivacy(types.PrivacyKeyPhoneNumber(),[types.PrivacyValueAllowUsers([777777])]))
        await self.emit(types.UpdateUserPhone(101,"999999999999"))
        await self.emit(types.UpdateUserPhone(HUMAN.id,"888888888888"))
        await self.emit(types.UpdateDialogFilterOrder([2,3]))
        await self.emit(types.UpdateNotifySettings(types.NotifyUsers(),types.PeerNotifySettings(show_previews=False)))
        await self.emit(types.UpdatePtsChanged())
        r=await self.account("account_events",after=cursor)
        self.assertTrue(r["ok"],r)
        rows=r["result"]
        self.assertEqual([row["kind"] for row in rows],["account_authorization_changed","account_privacy_changed",
            "account_profile_changed","account_folders_changed","account_notification_settings","provider_gap_signal"])
        self.assertTrue(all(row["identity"]=={**ACCOUNT,"target":None,"user_id":101,"bot_id":None} for row in rows))
        self.assertEqual(rows[1]["privacy_key"],"PrivacyKeyPhoneNumber")
        self.assertFalse(rows[4]["notifications"]["show_previews"])
        combined=str(self.core.journal.db.execute("SELECT payload FROM events").fetchall())
        for secret in ("987654321","private-device","private-location","777777","999999999999","888888888888"):
            self.assertNotIn(secret,combined)
        self.assertEqual(len(await self.peer_events("human")),1)
        self.assertEqual(await self.peer_events("saved"),[])
        r=await self.account("account_event_search",after=cursor,match={"kind":"account_privacy_changed"})
        self.assertEqual(r["result"]["events"],[rows[1]])
        r=await self.account("account_wait_event",after=cursor,match={"kind":"account_privacy_changed"},timeout_seconds=1)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"],rows[1])

    async def test_entitlement_and_media_update_signals_keep_account_and_peer_scope(self):
        await self.establish("human")
        await self.account("account_checkpoint")
        for u in (types.UpdateAutoSaveSettings(),types.UpdateSavedRingtones(),
                  types.UpdateRecentEmojiStatuses(),types.UpdateStarsBalance(types.StarsAmount(7,250000000)),
                  types.UpdateConfig(),
                  types.UpdateUserEmojiStatus(101,types.EmojiStatusEmpty()),
                  types.UpdateUserEmojiStatus(HUMAN.id,types.EmojiStatusEmpty())):
            await self.emit(u)
        rows=(await self.account("account_events"))["result"]
        self.assertEqual([r["kind"] for r in rows],["account_autosave_changed","account_ringtones_changed",
                         "account_emoji_statuses_changed","account_stars_changed","account_config_changed","account_profile_changed"])
        self.assertEqual(rows[3]["balance"],{"stars":7,"nanos":250000000})
        self.assertTrue(all(r["readback_required"] for r in rows))
        peer=await self.peer_events("human")
        self.assertEqual(len(peer),1)
        self.assertEqual(peer[0]["kind"],"peer_profile_changed")

    async def test_service_messages_are_distinct_and_not_duplicate_or_secret_raw_payload(self):
        await self.establish("group")
        peer=types.PeerChat(GROUP.id)
        ordinary=native_message(GROUP)
        await self.emit(types.UpdateNewMessage(ordinary,3,1))
        self.assertEqual(await self.peer_events("group"),[])
        await self.emit(types.UpdateNewMessage(types.MessageService(9,peer,date=NOW,
            action=types.MessageActionChatAddUser([HUMAN.id]),from_id=types.PeerUser(101)),4,1))
        await self.emit(types.UpdateNewMessage(types.MessageService(10,peer,date=NOW,
            action=types.MessageActionWebViewDataSentMe("fixture","raw-private-webapp-payload")),5,1))
        rows=await self.peer_events("group")
        self.assertEqual([row["kind"] for row in rows],["service_message","service_message"])
        self.assertEqual(rows[0]["participant_ids"],[HUMAN.id])
        self.assertEqual(rows[1]["service_action"],"MessageActionWebViewDataSentMe")
        self.assertNotIn("raw-private-webapp-payload",str(rows))
        await self.emit(types.UpdateNewMessage(types.MessageService(11,peer,date=NOW,
            action=types.MessageActionSuggestedPostApproval(rejected=True,reject_comment="private rejection",
                price=types.StarsTonAmount(1000)),reply_to=types.MessageReplyHeader(reply_to_msg_id=7)),6,1))
        event=(await self.peer_events("group"))[-1]
        self.assertEqual(event["proposal_message_id"],7)
        self.assertEqual(event["suggested_post_decision"]["price"],{"currency":"TON","nanograms":1000})
        self.assertTrue(event["suggested_post_decision"]["has_reject_comment"])
        self.assertNotIn("private rejection",str(event))


    async def test_community_and_photo_service_metadata_scope(self):
        await self.establish("supergroup")
        peer=types.PeerChannel(SUPERGROUP.id)
        community=peer_id(types.PeerChannel(820))
        photo=types.Photo(55,91,b"private-reference",NOW,[],1)
        for i,action in enumerate((types.MessageActionChangeCommunity(820),
                types.MessageActionChatJoinedViaCommunity(820),
                types.MessageActionChangeCommunity(),
                types.MessageActionChatEditPhoto(photo),
                types.MessageActionChatDeletePhoto()),1):
            await self.emit(types.UpdateNewChannelMessage(
                types.MessageService(id=i,peer_id=peer,date=NOW,action=action),i,1))
        rows=await self.peer_events("supergroup")
        self.assertEqual([r["community_marked_id"] for r in rows[:3]],[community,community,None])
        self.assertEqual(rows[3]["photo_id"],55)
        self.assertIsNone(rows[4]["photo_id"])
        self.assertTrue(all(r["readback_required"] for r in rows))
        self.assertNotIn("private-reference",str(rows))
        self.grant("custom_access",methods=["events"],peer_ids=[SID])
        filtered=await self.peer_events("supergroup")
        self.assertEqual([r["message_id"] for r in filtered],[3,4,5])

    async def test_explicit_recovery_is_queued_not_complete_and_preserves_cursor(self):
        await self.establish("channel")
        await self.emit(types.UpdateChannelTooLong(CHANNEL.id,pts=20))
        before=(await self.peer_events("channel"))[-1]["seq"]
        self.client.catch_up.reset_mock()
        r=await self.call("channel","observation_recover")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["cursor_before"],before)
        self.assertEqual(r["result"]["cursor_after"],before)
        self.assertEqual(r["result"]["recovery"],"difference_requested")
        self.assertFalse(r["result"]["complete"])
        self.assertTrue(r["result"]["readback_required"])
        self.client.catch_up.assert_awaited_once()
        r=await self.account("account_observation_recover")
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["complete"])
        self.assertEqual(self.client.catch_up.await_count,2)
        r=await self.account("account_diagnostics")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["association"],"historical")
        self.assertEqual(r["result"]["event_cursor"],0)

    async def test_existing_grant_filters_related_events_across_pages_and_replay(self):
        await self.establish("group")
        for i in range(105):
            await self.emit(types.UpdateChatParticipantAdd(GROUP.id,505,101,NOW,i+1))
        await self.emit(types.UpdateChatParticipantAdd(GROUP.id,HUMAN.id,101,NOW,106))
        self.grant("custom_access",methods=["events","event_search","wait_event","scenario_run","scenario_status","identity"],
                   peer_ids=[GID,HUMAN.id])
        rows=await self.peer_events("group",limit=1)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["participant_id"],HUMAN.id)
        r=await self.call("group","event_search",limit=1,match={"kind":"participant_update"})
        self.assertEqual(r["result"]["events"],rows)
        r=await self.call("group","wait_event",after=0,match={"kind":"participant_update"},timeout_seconds=1)
        self.assertEqual(r["result"],rows[0])
        plan={"run_id":"native-event","steps":[{"id":"wait","action":"wait_event","scope":{**ACCOUNT,"target":"group"},
            "args":{"after":0,"timeout_seconds":1,"match":{"kind":"participant_update"}}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.grant("custom_access",methods=["scenario_status","events","event_search","wait_event","identity"],peer_ids=[GID])
        r=await self.core.dispatch("scenario_status",{"run_id":"native-event"})
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(await self.peer_events("group"),[])

    async def test_pending_observation_scan_restarts_under_actual_grant_cas(self):
        await self.establish("group")
        # The first internal page has only one visible related peer.
        # A later page contains enough authorized results to fill the limit.
        for i, participant in enumerate([505] + [606]*99 + [HUMAN.id]*3, 1):
            await self.emit(types.UpdateChatParticipantAdd(GROUP.id,participant,101,NOW,i))
        methods=["events","event_search","identity"]
        broad={"mode":"custom_access","methods":methods,"peer_ids":[GID,505,HUMAN.id]}
        narrow={"mode":"custom_access","methods":methods,"peer_ids":[GID,HUMAN.id]}
        async def cas(old,new):
            r=await self.core.dispatch("operator_access_set",{**ACCOUNT,"expected":old,"grant":new},
                                       trusted_caller="operator")
            self.assertTrue(r["ok"],r)
        await cas(None,broad)
        for method,old,new in (("events",broad,narrow),("event_search",broad,narrow),
                               ("event_search",narrow,broad)):
            if self.core.accounts["alice"].ai_access.model_dump(exclude_none=True)!=old:
                await cas(self.core.accounts["alice"].ai_access.model_dump(exclude_none=True),old)
            tasks=[]
            original=self.core.journal.events
            def page(*args):
                result=original(*args)
                if not tasks:
                    tasks.append(asyncio.create_task(cas(old,new)))
                return result
            params={"limit":2}
            if method=="event_search":
                params["match"]={"kind":"participant_update"}
            with patch.object(self.core.journal,"events",side_effect=page):
                r=await self.call("group",method,**params)
            await asyncio.gather(*tasks)
            self.assertTrue(r["ok"],r)
            # Match the complete prefix, cursor and scan accounting from a
            # fresh query under the new grant, not just filter a stale page.
            self.assertEqual(r,await self.call("group",method,**params))
            rows=r["result"] if method=="events" else r["result"]["events"]
            self.assertEqual([e["participant_id"] for e in rows],
                             [HUMAN.id,HUMAN.id] if new==narrow else [505,HUMAN.id])
        tasks=[]
        def page(*args):
            rows=original(*args)
            if not tasks:
                tasks.append(asyncio.create_task(cas(broad,{"mode":"custom_access",
                                                           "methods":["identity"],"peer_ids":[GID]})))
            return rows
        with patch.object(self.core.journal,"events",side_effect=page):
            r=await self.call("group","event_search",limit=2,match={"kind":"participant_update"})
        await asyncio.gather(*tasks)
        self.assertEqual(r["error"]["kind"],"authority_method_denied",r)
        self.assertNotIn("result",r)

    async def test_wait_result_handoff_rechecks_actual_grant_cas(self):
        await self.establish("group")
        await self.account("account_checkpoint")
        await self.emit(types.UpdateChatParticipantAdd(GROUP.id,HUMAN.id,101,NOW,1))
        await self.emit(types.UpdateSavedDialogPinned(types.DialogPeer(types.PeerUser(HUMAN.id)),pinned=True))
        methods=["wait_event","account_wait_event","identity","account_identity"]
        broad={"mode":"custom_access","methods":methods,"peer_ids":[GID,HUMAN.id]}
        async def cas(old,new):
            r=await self.core.dispatch("operator_access_set",{**ACCOUNT,"expected":old,"grant":new},
                                       trusted_caller="operator")
            self.assertTrue(r["ok"],r)
        await cas(None,broad)
        for method,scope,kind in (
                ("wait_event",{**ACCOUNT,"target":"group"},"participant_update"),
                ("account_wait_event",ACCOUNT,"saved_dialog_pin_changed")):
            params={**scope,"after":0,"match":{"kind":kind},"timeout_seconds":1}
            allowed=await self.core.dispatch(method,params)
            self.assertTrue(allowed["ok"],allowed)
            timeout_params={**params,"match":{"kind":"absent"},"timeout_seconds":0}
            timed_out=await self.core.dispatch(method,timeout_params)
            self.assertEqual(timed_out["error"]["kind"],"event_timeout")
            self.assertIn("diagnostics",timed_out["result"])
            changes=[
                ({"mode":"custom_access","methods":[m for m in methods if m!=method],
                  "peer_ids":[GID,HUMAN.id]},"authority_method_denied",params),
                ({"mode":"custom_access","methods":methods,"peer_ids":[GID]},
                 "authority_peer_denied",params),
                ({"mode":"custom_access","methods":[m for m in methods if m!=method],
                  "peer_ids":[GID,HUMAN.id]},"authority_method_denied",
                 timeout_params),
            ]
            if method=="wait_event":
                changes.append(({"mode":"custom_access","methods":methods,"peer_ids":[HUMAN.id]},
                                "authority_peer_denied",params))
            for narrowed,error,request in changes:
                with self.subTest(method=method,grant=narrowed,match=request["match"]):
                    original=self.core.observations._wait
                    tasks=[]
                    child_results=[]
                    async def change_after_child(child):
                        # This is a real registry CAS, scheduled before the
                        # task wakeup of the awaiting delegated caller.
                        self.assertTrue(child.done())
                        await cas(broad,narrowed)
                    async def finish(*args,**kwargs):
                        result=await original(*args,**kwargs)
                        child_results.append(result)
                        tasks.append(asyncio.create_task(change_after_child(asyncio.current_task())))
                        return result
                    with patch.object(self.core.observations,"_wait",side_effect=finish):
                        result=await self.core.dispatch(method,request)
                    handoff_grant=self.core.accounts["alice"].ai_access.model_dump(exclude_none=True)
                    await asyncio.gather(*tasks)
                    # Restore in every case, including a reproduced failure,
                    # so subsequent cases independently exercise the race.
                    try:
                        self.assertEqual(handoff_grant,narrowed)
                        self.assertEqual(len(child_results),1)
                        if request["timeout_seconds"]==0:
                            self.assertEqual(child_results[0]["error"]["kind"],"event_timeout")
                            self.assertIn("diagnostics",child_results[0]["result"])
                        else:
                            self.assertEqual(child_results[0],allowed)
                        # The local operator is not subject to the delegated grant.
                        operator=await self.core.dispatch(method,params,trusted_caller="operator")
                        self.assertEqual(operator,allowed)
                        self.assertEqual(result.get("error",{}).get("kind"),error,result)
                        self.assertNotIn("result",result)
                        self.assertFalse(self.core.observations.active)
                    finally:
                        await cas(narrowed,broad)
                    self.assertEqual(await self.core.dispatch(method,params),allowed)
            entered,cancelled=asyncio.Event(),asyncio.Event()
            async def blocked(*args):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            identity="identity" if method=="wait_event" else "account_identity"
            with patch.object(self.session,identity,side_effect=blocked):
                caller=asyncio.create_task(self.core.dispatch(method,{**timeout_params,
                                                                    "timeout_seconds":60}))
                try:
                    await asyncio.wait_for(entered.wait(),2)
                finally:
                    caller.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await caller
            self.assertTrue(cancelled.is_set())
            self.assertFalse(self.core.observations.active)

    async def test_account_wait_scenario_reuses_observation_budget_and_durable_evidence(self):
        await self.establish()
        r=await self.account("account_checkpoint")
        self.assertTrue(r["ok"],r)
        await self.emit(types.UpdatePrivacy(types.PrivacyKeyStatusTimestamp(),[]))
        plan={"run_id":"account-native-event","steps":[{"id":"wait","action":"account_wait_event","scope":ACCOUNT,
            "args":{"after":r["result"]["cursor"],"timeout_seconds":1,"match":{"kind":"account_privacy_changed"}}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"wait","path":["result","privacy_key"]},
                                                   "equals":"PrivacyKeyStatusTimestamp"}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        await self.core.close()
        self.core=Core(self.state,adapter=NativeContextSession)
        self.session=self.core.sessions["alice"]
        self.client=self.session.fake
        self.grant()
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.client.assert_not_awaited()

    async def test_invalid_and_stale_native_updates_are_not_routed_as_valid_evidence(self):
        await self.establish("group")
        await self.session._observe_raw(AsyncMock(),types.UpdateChatParticipantAdd(GROUP.id,HUMAN.id,101,NOW,1))
        await self.emit(types.UpdateChatParticipantAdd(CHANNEL.id+1,HUMAN.id,101,NOW,1))
        await self.emit(types.UpdateChannelParticipant(CHANNEL.id,NOW,101,HUMAN.id,7,
                       new_participant=types.ChannelParticipant(505,NOW)))
        self.assertEqual(await self.peer_events("group"),[])
        r=await self.account("account_diagnostics")
        self.assertEqual(r["result"]["connection"]["last_observation_failure"]["error_kind"],"membership_identity_mismatch")
        self.assertEqual((await self.account("account_events"))["result"],[])
