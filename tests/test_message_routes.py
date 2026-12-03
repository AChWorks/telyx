# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native route/actor verification with serialized TL requests and durable Core."""
import copy
import unittest
from datetime import datetime,timezone
from unittest.mock import Mock
from telethon import functions,types,utils
from telyx.config import AccountAccess
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,CHANNEL,HUMAN,OTHER_CHANNEL,native_message
from test_chat_management import ACCOUNT,PHOTO,channel_full

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)
ACTOR=101
OTHER=types.User(513,first_name="Second fixture",access_hash=5)


class MessageRouteTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    async def mono_fixture(self,admin):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        mono=types.Channel(901,"Private fixture",PHOTO,STAMP,megagroup=True,
            monoforum=True,creator=False,access_hash=22,linked_monoforum_id=CHANNEL.id)
        parent=copy.deepcopy(CHANNEL)
        parent.creator=admin
        parent.linked_monoforum_id=mono.id
        parent.broadcast_messages_allowed=True
        mid=peer_id(mono)
        thread=HUMAN.id if admin else ACTOR
        subject=types.PeerUser(thread)
        foreign=types.PeerUser(OTHER.id)
        state={"next":100,"wrong":False,"lost":False}
        calls=[]
        def message(i,who=subject,text="Fixture",out=False):
            sender=types.PeerChannel(CHANNEL.id) if admin and out else types.PeerUser(ACTOR if out else who.user_id)
            m=native_message(mono,mid=i,sender=sender,text=text,outgoing=out)
            m.date=STAMP
            m.saved_peer_id=who
            return m
        messages={10:message(10),11:message(11,foreign)}
        originals={8:native_message(HUMAN,mid=8,text="Source")}
        row=types.MonoForumDialog(subject,10,0,0,1,0,unread_mark=True)
        dialog=types.Dialog(types.PeerChannel(mono.id),10,0,0,1,0,0,0,
                            types.PeerNotifySettings(),unread_mark=True)
        base_entity=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda selector: {mid:mono,OTHER.id:OTHER}.get(selector) or base_entity(selector)
        self.client.get_input_entity.side_effect=utils.get_input_peer
        async def get_messages(entity,ids=None,**kwargs):
            mapping=messages if peer_id(entity)==mid else originals
            if isinstance(ids,list):
                return [copy.deepcopy(mapping.get(i)) for i in ids]
            return copy.deepcopy(mapping.get(ids))
        self.client.get_messages.side_effect=get_messages
        async def edit(entity,i,text,**kwargs):
            self.assertEqual(peer_id(entity),mid)
            messages[i].message=text
            messages[i].entities=kwargs.get("formatting_entities")
            return copy.deepcopy(messages[i])
        async def delete(entity,ids,**kwargs):
            self.assertEqual(peer_id(entity),mid)
            for i in ids:messages.pop(i)
            return [types.messages.AffectedMessages(1,1)]
        self.client.edit_message.side_effect=edit
        self.client.delete_messages.side_effect=delete
        def check_reply(reply):
            if admin:
                self.assertIsNotNone(reply)
                self.assertEqual(peer_id(reply.monoforum_peer_id),thread)
                self.assertIsNone(getattr(reply,"top_msg_id",None))
            elif isinstance(reply,types.InputReplyToMessage):
                self.assertIsNone(reply.monoforum_peer_id)
            else:
                self.assertIsNone(reply)
        def make(i,text,reply):
            m=message(i,foreign if state["wrong"] else subject,text,True)
            if isinstance(reply,types.InputReplyToMessage):
                m.reply_to=types.MessageReplyHeader(reply_to_msg_id=reply.reply_to_msg_id)
            return m
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.channels.GetFullChannelRequest):
                self.assertEqual(peer_id(req.channel),mid)
                full=channel_full(copy.deepcopy(mono),"fixture")
                full.chats.extend([copy.deepcopy(parent),copy.deepcopy(mono),copy.deepcopy(parent)])
                return full
            if isinstance(req,functions.messages.GetSavedDialogsByIDRequest):
                self.assertTrue(admin)
                self.assertEqual(peer_id(req.parent_peer),mid)
                self.assertEqual(peer_id(req.ids[0]),thread)
                return types.messages.SavedDialogs([copy.deepcopy(row)],[],[],[])
            if isinstance(req,functions.messages.GetSavedDialogsRequest):
                self.assertTrue(admin)
                return types.messages.SavedDialogs([copy.deepcopy(row)],[],[],[])
            if isinstance(req,functions.messages.GetPeerDialogsRequest):
                self.assertFalse(admin)
                return types.messages.PeerDialogs([copy.deepcopy(dialog)],[],[],[],types.updates.State(0,0,STAMP,0,0))
            if isinstance(req,(functions.messages.GetSavedHistoryRequest,functions.messages.GetHistoryRequest)):
                self.assertEqual(isinstance(req,functions.messages.GetSavedHistoryRequest),admin)
                if admin:
                    self.assertEqual(peer_id(req.peer),thread)
                    self.assertEqual(peer_id(req.parent_peer),mid)
                else:self.assertEqual(peer_id(req.peer),mid)
                return types.messages.Messages([copy.deepcopy(m) for m in messages.values()
                    if peer_id(m.saved_peer_id)==thread],[],[],[])
            if isinstance(req,functions.messages.MarkDialogUnreadRequest):
                self.assertEqual(req.parent_peer is not None,admin)
                self.assertEqual(peer_id(req.peer.peer),thread if admin else mid)
                (row if admin else dialog).unread_mark=bool(req.unread)
                return True
            if isinstance(req,functions.messages.SaveDraftRequest):
                check_reply(req.reply_to)
                (row if admin else dialog).draft=(types.DraftMessage(req.message,STAMP,
                    no_webpage=req.no_webpage,reply_to=req.reply_to,entities=req.entities)
                    if req.message else types.DraftMessageEmpty())
                return True
            if isinstance(req,(functions.messages.ReadSavedHistoryRequest,functions.channels.ReadHistoryRequest)):
                self.assertEqual(isinstance(req,functions.messages.ReadSavedHistoryRequest),admin)
                (row if admin else dialog).read_inbox_max_id=req.max_id
                return True
            if isinstance(req,(functions.messages.SendMessageRequest,functions.messages.SendMediaRequest,
                               functions.messages.ForwardMessagesRequest)):
                check_reply(req.reply_to)
                if state["lost"]:raise ConnectionError()
                state["next"]+=1;i=state["next"]
                if isinstance(req,functions.messages.ForwardMessagesRequest):
                    self.assertEqual(peer_id(req.to_peer),mid)
                    self.assertIsNone(req.top_msg_id)
                    text=originals[req.id[0]].raw_text
                    random_id=req.random_id[0]
                else:
                    self.assertEqual(peer_id(req.peer),mid)
                    text=req.message;random_id=req.random_id
                m=make(i,text,req.reply_to)
                if isinstance(req,functions.messages.SendMediaRequest):
                    media=req.media
                    if isinstance(media,types.InputMediaUploadedDocument):
                        from test_media import document
                        m.media=document()
                    else:
                        m.media=types.MessageMediaContact(media.phone_number,media.first_name,media.last_name,media.vcard,0)
                m.entities=getattr(req,"entities",None)
                messages[i]=m
                return types.Updates([types.UpdateMessageID(i,random_id)],[],[],STAMP,1)
            raise AssertionError(type(req))
        self.client.side_effect=native
        result=await self.core.dispatch("peer_associate",{**ACCOUNT,"marked_id":mid})
        self.assertTrue(result["ok"],result)
        return result["result"]["target"],mid,thread,messages,calls,state

    async def good(self,target,method,**args):
        r=await self.call(target,method,**args)
        self.assertTrue(r["ok"],r)
        return r["result"]

    async def test_admin_thread_send_reply_edit_delete_payload_forward_and_state(self):
        alias,mid,thread,messages,calls,state=await self.mono_fixture(True)
        p={"thread_peer_id":thread}
        self.assertEqual((await self.good(alias,"monoforum_read",**p))["thread_peer_id"],thread)
        self.assertEqual((await self.good(alias,"history",**p))[0]["thread_peer_id"],thread)
        unread=await self.good(alias,"monoforum_unread_set",operation_id="unread",unread=False,**p)
        self.assertFalse(unread["thread"]["unread_mark"])
        draft=await self.good(alias,"monoforum_draft_set",operation_id="draft",text="Fixture draft",**p)
        self.assertEqual(draft["thread"]["draft"]["text"],"Fixture draft")
        await self.good(alias,"monoforum_draft_set",operation_id="draft-reply",text="Reply",reply_to=10,**p)
        self.assertIsNone((await self.good(alias,"monoforum_draft_set",operation_id="clear",text="",**p))["thread"]["draft"])
        await self.good(alias,"monoforum_read_history",operation_id="read",**p)
        first=await self.good(alias,"send",operation_id="first",text="Fixture",**p)
        self.assertEqual(first["thread_peer_id"],thread)
        self.assertEqual(first["sender_id"],peer_id(CHANNEL))
        reply=await self.good(alias,"send",operation_id="reply",text="Reply",reply_to=10,**p)
        await self.good(alias,"send_payload",operation_id="contact",payload={"kind":"contact",
            "first_name":"Synthetic fixture","phone_number":"12345"},**p)
        await self.good(alias,"forward_messages",operation_id="forward",source_target="human",message_ids=[8],**p)
        edited=await self.good(alias,"edit_message",operation_id="edit",message_id=first["message_id"],text="Edited",**p)
        self.assertEqual(edited["text"],"Edited")
        await self.good(alias,"delete_message",operation_id="delete",message_id=reply["message_id"],revoke=True,**p)
        self.assertNotIn(reply["message_id"],messages)
        before=len([c for c in calls if isinstance(c,functions.messages.SendMessageRequest)])
        denied=await self.call(alias,"send",operation_id="wrong-reply",text="No",reply_to=11,**p)
        self.assertEqual(denied["error"]["kind"],"monoforum_reply_message_mismatch")
        self.assertEqual(len([c for c in calls if isinstance(c,functions.messages.SendMessageRequest)]),before)
        state["wrong"]=True
        unknown=await self.call(alias,"send",operation_id="wrong-readback",text="No",**p)
        self.assertEqual(unknown["outcome"],"outcome_unknown")
        self.assertEqual(unknown["progress"]["thread_peer_id"],thread)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",methods=["send","operation","operation_list","history"],peer_ids=[mid])
        self.assertEqual((await self.call(alias,"send",operation_id="denied",text="No",**p))["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call(alias,"operation",operation_id="first"))["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.good(alias,"operation_list"))["operations"],[])

    async def test_user_own_thread_uses_ordinary_native_requests(self):
        alias,mid,thread,_,calls,_=await self.mono_fixture(False)
        p={"thread_peer_id":thread}
        result=await self.good(alias,"monoforum_list")
        self.assertEqual([r["marked_id"] for r in result["peers"]],[ACTOR])
        await self.good(alias,"monoforum_read",**p)
        await self.good(alias,"monoforum_history",**p)
        await self.good(alias,"monoforum_read_history",operation_id="read-own",**p)
        await self.good(alias,"monoforum_unread_set",operation_id="unread-own",unread=False,**p)
        await self.good(alias,"monoforum_draft_set",operation_id="draft-own",text="Fixture",reply_to=10,**p)
        sent=await self.good(alias,"send",operation_id="own-send",text="Fixture")
        self.assertEqual(sent["thread_peer_id"],ACTOR)
        await self.good(alias,"send",operation_id="own-reply",text="Reply",reply_to=10,**p)
        denied=await self.call(alias,"send",operation_id="foreign",text="No",thread_peer_id=OTHER.id)
        self.assertEqual(denied["error"]["kind"],"monoforum_thread_not_available_to_actor")
        self.assertFalse(any(isinstance(c,(functions.messages.GetSavedDialogsRequest,
            functions.messages.GetSavedDialogsByIDRequest,functions.messages.GetSavedHistoryRequest,
            functions.messages.ReadSavedHistoryRequest)) for c in calls))


    async def check_monoforum_artifact_authority(self,admin):
        from test_media import CONTENT,document
        from hashlib import sha256
        alias,mid,thread,messages,_,_=await self.mono_fixture(admin)
        for m in messages.values():
            m.media=document()
        async def download(m,*,file,**kwargs):
            if file is bytes:
                return CONTENT
            file.write(CONTENT)
            return file
        self.client.download_media.side_effect=download
        fields={"thread_peer_id":thread} if admin else {}
        if admin:
            rejected=await self.call(alias,"download_media",message_id=10)
            self.assertFalse(rejected["ok"],rejected)
        rejected=await self.call(alias,"download_artifact",message_id=11,**fields)
        self.assertEqual(rejected["error"]["kind"],"media_message_context_mismatch",rejected)
        self.client.download_media.assert_not_called()
        value=await self.good(alias,"download_artifact",message_id=10,**fields)
        self.assertEqual(value["thread_peer_id"],thread)
        self.assertEqual(value["content_sha256"],sha256(CONTENT).hexdigest())
        ref=value["artifact"]
        self.assertEqual((await self.good(alias,"artifact_info",artifact=ref,**fields))["status"],"complete")
        self.assertEqual((await self.good(alias,"artifact_info",artifact=ref,thread_peer_id=thread))["status"],"complete")
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["download_artifact","artifact_info"],peer_ids=[mid])
        denied=await self.call(alias,"artifact_info",artifact=ref,**fields)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied",denied)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        await self.good(alias,"artifact_delete",artifact=ref,thread_peer_id=thread)

    async def test_admin_monoforum_artifact_authority(self):
        await self.check_monoforum_artifact_authority(True)

    async def test_user_monoforum_artifact_authority(self):
        await self.check_monoforum_artifact_authority(False)

    async def check_suggested_post_flow(self,admin):
        alias,mid,thread,messages,calls,state=await self.mono_fixture(admin)
        base=self.client.side_effect
        decisions=[]
        sends=[]
        lost=False
        wrong_comment_peer=False
        async def provider(req):
            if isinstance(req,(functions.messages.SendMessageRequest,functions.messages.SendMediaRequest)):
                response=await base(req)
                if req.suggested_post is not None:
                    sends.append(req)
                    message=messages[state["next"]]
                    message.suggested_post=copy.deepcopy(req.suggested_post)
                return response
            if isinstance(req,functions.messages.ToggleSuggestedPostApprovalRequest):
                decisions.append(req)
                bytes(req)
                self.assertEqual(peer_id(req.peer),mid)
                proposal=messages[req.msg_id].suggested_post
                proposal.accepted=not req.reject
                proposal.rejected=bool(req.reject)
                if req.schedule_date is not None:
                    proposal.schedule_date=req.schedule_date
                if lost:
                    raise ConnectionError("lost reply")
                if req.reject_comment is not None:
                    i=max(messages)+1
                    service=types.MessageService(i,types.PeerChannel(901),date=STAMP,
                        action=types.MessageActionSuggestedPostApproval(rejected=True,reject_comment=req.reject_comment),
                        saved_peer_id=types.PeerUser(thread),
                        reply_to=types.MessageReplyHeader(reply_to_msg_id=req.msg_id,
                            reply_to_peer_id=types.PeerChannel(9999) if wrong_comment_peer else None),out=True)
                    messages[i]=service
                    return types.Updates([types.UpdateNewChannelMessage(service,1,1)],[],[],STAMP,1)
                return types.Updates([],[],[],STAMP,1)
            return await base(req)
        self.client.side_effect=provider
        p={"thread_peer_id":thread} if admin else {}
        request={"operation_id":"free-proposal","text":"Synthetic suggested post",
                 "schedule_at":"2027-01-01T01:00:00+01:00",**p}
        result=await self.call(alias,"suggested_post_propose_free",**request)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["thread_peer_id"],thread)
        self.assertEqual(result["result"]["suggested_post"],{"state":"pending","price":None,
            "schedule_at":"2027-01-01T00:00:00+00:00"})
        self.assertEqual(await self.call(alias,"suggested_post_propose_free",**request),result)
        self.assertEqual(len(sends),1)
        from test_media import CONTENT,CONTENT64
        async def convert(stream,**options):
            self.assertEqual(stream.read(),CONTENT)
            return None,types.InputMediaUploadedDocument(types.InputFile(1,1,stream.name,""),
                "application/octet-stream",[]),False
        self.client._file_to_media.side_effect=convert
        file_args={"operation_id":"media-proposal","filename":"fixture.bin","content_base64":CONTENT64,
                   "caption":"File post","force_document":True,"schedule_at":request["schedule_at"],**p}
        file_result=await self.call(alias,"suggested_post_propose_media_free",**file_args)
        self.assertTrue(file_result["ok"],file_result)
        self.assertEqual(file_result["result"]["suggested_post"]["price"],None)
        self.assertEqual(file_result["result"]["media"]["kind"],"document")
        self.assertEqual(await self.call(alias,"suggested_post_propose_media_free",**file_args),file_result)
        payload=await self.good(alias,"suggested_post_propose_payload_free",operation_id="payload-proposal",
            payload={"kind":"contact","phone_number":"12345","first_name":"Fixture"},**p)
        self.assertTrue(payload["payload_verified"])
        self.assertEqual(payload["suggested_post"]["price"],None)
        self.assertEqual(len(sends),3)
        proposal_mid=result["result"]["message_id"]
        selected=await self.good(alias,"suggested_post_read",message_id=proposal_mid,**p)
        self.assertTrue(selected["outgoing"])
        rejected=await self.call(alias,"suggested_post_decide_free",operation_id="outgoing",
                                 message_id=proposal_mid,approve=True,**p)
        self.assertEqual(rejected["error"]["kind"],"suggested_post_incoming_required",rejected)
        messages[10].suggested_post=types.SuggestedPost(price=types.StarsAmount(123,0))
        paid=await self.good(alias,"suggested_post_read",message_id=10,**p)
        self.assertEqual(paid["suggested_post"]["price"],{"currency":"XTR","amount":123,"nanos":0})
        denied=await self.call(alias,"suggested_post_decide_free",operation_id="paid",
                               message_id=10,approve=True,**p)
        self.assertEqual(denied["error"]["kind"],"suggested_post_paid_effect_not_in_free_method",denied)
        messages[11].suggested_post=types.SuggestedPost()
        denied=await self.call(alias,"suggested_post_decide_free",operation_id="foreign",
                               message_id=11,approve=True,**p)
        self.assertEqual(denied["error"]["kind"],"suggested_post_message_mismatch",denied)
        self.assertEqual(decisions,[])
        messages[10].suggested_post=types.SuggestedPost()
        counter=await self.good(alias,"suggested_post_propose_free",operation_id="counterproposal",
                                text="Counter",reply_to=10,**p)
        self.assertEqual(counter["reply_to"],10)
        decision={"operation_id":"approve","message_id":10,"approve":True,
                  "schedule_at":"2027-01-01T00:00:00Z",**p}
        accepted=await self.call(alias,"suggested_post_decide_free",**decision)
        self.assertTrue(accepted["ok"],accepted)
        self.assertEqual(accepted["result"]["suggested_post"]["state"],"accepted")
        self.assertEqual(await self.call(alias,"suggested_post_decide_free",**decision),accepted)
        self.assertEqual(len(decisions),1)
        # Restore only this synthetic fixture to exercise the independent rejection path.
        messages[10].suggested_post=types.SuggestedPost()
        rejection=await self.good(alias,"suggested_post_decide_free",operation_id="reject",message_id=10,
                                  approve=False,reject_comment="Synthetic note",**p)
        self.assertTrue(rejection["reject_comment_verified"])
        self.assertEqual(rejection["suggested_post"]["state"],"rejected")
        self.assertNotIn("Synthetic note",str(rejection))
        messages[10].suggested_post=types.SuggestedPost()
        lost=True
        args={"operation_id":"lost-decision","message_id":10,"approve":True,**p}
        unknown=await self.call(alias,"suggested_post_decide_free",**args)
        self.assertEqual(unknown["outcome"],"outcome_unknown",unknown)
        self.assertEqual(unknown["progress"]["thread_peer_id"],thread)
        self.assertEqual(await self.call(alias,"suggested_post_decide_free",**args),unknown)
        self.assertEqual(len(decisions),3)
        lost=False
        wrong_comment_peer=True
        messages[10].suggested_post=types.SuggestedPost()
        bad=await self.call(alias,"suggested_post_decide_free",operation_id="wrong-comment-peer",
                            message_id=10,approve=False,reject_comment="Synthetic note",**p)
        self.assertEqual(bad["outcome"],"outcome_unknown",bad)
        self.assertEqual(len(decisions),4)

    async def test_admin_suggested_post_flow(self):
        await self.check_suggested_post_flow(True)

    async def test_user_suggested_post_flow(self):
        await self.check_suggested_post_flow(False)

    async def test_explicit_sender_observes_provider_default_without_implicit_restore(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        calls=[];messages={}
        default=types.PeerUser(ACTOR)
        sender=peer_id(OTHER_CHANNEL)
        async def native(req):
            nonlocal default
            calls.append(req);bytes(req)
            if isinstance(req,functions.channels.GetFullChannelRequest):
                full=channel_full(CHANNEL,"fixture");full.full_chat.default_send_as=default
                return full
            if isinstance(req,functions.channels.GetSendAsRequest):
                return types.channels.SendAsPeers([types.SendAsPeer(types.PeerChannel(OTHER_CHANNEL.id))],
                    [OTHER_CHANNEL],[])
            if isinstance(req,functions.messages.SendMessageRequest):
                self.assertEqual(peer_id(req.send_as),sender)
                m=native_message(CHANNEL,mid=77,sender=types.PeerChannel(OTHER_CHANNEL.id),text=req.message)
                messages[77]=m
                default=types.PeerChannel(OTHER_CHANNEL.id)
                return types.Updates([types.UpdateMessageID(77,req.random_id)],[],[],STAMP,1)
            raise AssertionError(type(req))
        self.client.side_effect=native
        self.client.get_messages.side_effect=lambda entity,ids=None,**kw:messages[ids]
        args={"operation_id":"explicit","text":"Fixture","send_as_id":sender}
        r=await self.good("channel","send",**args)
        self.assertEqual(r["send_as_id"],sender)
        self.assertEqual(r["sender_id"],sender)
        self.assertEqual((await self.good("channel","chat_send_as_read"))["stored_default_send_as_id"],sender)
        self.assertEqual((await self.good("channel","send",**args))["message_id"],77)
        self.assertEqual(sum(isinstance(c,functions.messages.SendMessageRequest) for c in calls),1)
        self.assertFalse(any(isinstance(c,functions.messages.SaveDefaultSendAsRequest) for c in calls))
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["send","operation","operation_list"],peer_ids=[peer_id(CHANNEL)])
        self.assertEqual((await self.call("channel","send",**args))["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("channel","operation",operation_id="explicit"))["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.good("channel","operation_list"))["operations"],[])


del ContextTests
