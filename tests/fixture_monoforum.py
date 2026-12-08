# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.


"""Shared synthetic channel direct-message route fixture."""

import copy
from datetime import datetime, timezone
from telethon import functions, types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from fixture_chats import channel_full, ACCOUNT, PHOTO
from fixture_peers import CHANNEL, HUMAN, native_message


STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


async def monoforum_fixture(self,mode="normal",count=105):
    self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
    channel=copy.deepcopy(CHANNEL)
    channel.creator=True
    mono=types.Channel(901,"Direct messages",PHOTO,STAMP,megagroup=True,
                       monoforum=True,creator=False,access_hash=22,linked_monoforum_id=channel.id)
    mmid=peer_id(mono)
    users=[copy.deepcopy(HUMAN)]+[
        types.User(500+i,first_name="Fixture",access_hash=900+i) for i in range(count-1)]
    entities={peer_id(x):x for x in (channel,mono,*users)}
    dialogs={user.id:types.MonoForumDialog(types.PeerUser(user.id),5000-i*2,
             0,0,2,1,unread_mark=True,nopaid_messages_exception=i==0)
             for i,user in enumerate(users)}
    state={"price":0}
    writes=[]
    calls=[]
    original=self.client.get_entity.side_effect
    async def entity(selector):
        return copy.deepcopy(entities[selector]) if selector in entities else original(selector)
    self.client.get_entity.side_effect=entity
    def message(mid,thread):
        m=native_message(mono,mid=mid,sender=types.PeerUser(thread),outgoing=False)
        m.date=STAMP
        m.saved_peer_id=types.PeerUser(thread)
        return m
    def enable(value=True,stars=0):
        channel.broadcast_messages_allowed=value
        channel.linked_monoforum_id=mono.id if value else None
        state["price"]=stars
    async def native(req):
        calls.append(req)
        bytes(req)
        if isinstance(req,functions.channels.GetFullChannelRequest):
            target=entities[peer_id(req.channel)]
            if writes and mode=="readback_lost" and target.id==mono.id:
                raise ConnectionError()
            full=channel_full(copy.deepcopy(target),"Fixture")
            if target.id==mono.id:
                full.chats.extend([copy.deepcopy(channel),copy.deepcopy(target)])
                full.full_chat.send_paid_messages_stars=state["price"]
                if writes and mode=="wrong_parent":
                    for item in full.chats:
                        if item.id==mono.id:item.linked_monoforum_id=channel.id+1
            return full
        if isinstance(req,functions.account.GetPaidMessagesRevenueRequest):
            self.assertEqual(peer_id(req.parent_peer),mmid)
            self.assertIn(peer_id(req.user_id),dialogs)
            return types.account.PaidMessagesRevenue(17)
        if isinstance(req,functions.channels.UpdatePaidMessagesPriceRequest):
            self.assertEqual(peer_id(req.channel),peer_id(channel))
            writes.append(req)
            if mode=="lost":
                raise ConnectionError()
            enable(bool(req.broadcast_messages_allowed),req.send_paid_messages_stars)
            return types.Updates([],[],[channel,mono],STAMP,1)
        if isinstance(req,(functions.messages.GetSavedDialogsRequest,
                           functions.messages.GetSavedDialogsByIDRequest,
                           functions.messages.GetSavedHistoryRequest,
                           functions.messages.ReadSavedHistoryRequest)):
            self.assertEqual(peer_id(req.parent_peer),mmid)
        if isinstance(req,functions.messages.GetSavedDialogsRequest):
            ids=list(dialogs)
            start=ids.index(peer_id(req.offset_peer))+1 if req.offset_id else 0
            selected=ids[start:start+req.limit]
            rows=[copy.deepcopy(dialogs[i]) for i in selected]
            messages=[message(dialogs[i].top_message,i) for i in selected]
            if mode=="bad_cursor" and messages:
                messages[-1].saved_peer_id=types.PeerUser(999999)
            return types.messages.SavedDialogsSlice(len(ids),rows,messages,[],
                                                    [entities[i] for i in selected])
        if isinstance(req,functions.messages.GetSavedDialogsByIDRequest):
            uid=peer_id(req.ids[0])
            row=copy.deepcopy(dialogs[uid])
            if mode=="wrong_dialog":
                row.peer=types.PeerUser(999999)
            return types.messages.SavedDialogs([row],[],[],[entities[uid]])
        if isinstance(req,functions.messages.GetSavedHistoryRequest):
            uid=peer_id(req.peer)
            top=dialogs[uid].top_message
            mids=[i for i in (top,top-1) if not req.offset_id or i<req.offset_id][:req.limit]
            msgs=[message(i,uid) for i in mids]
            if mode=="wrong_message" and msgs:
                msgs[0].saved_peer_id=types.PeerUser(999999)
            if len(mids)<2 and mids:
                return types.messages.MessagesSlice(2,msgs,[],[],[])
            return types.messages.Messages(msgs,[],[],[])
        if isinstance(req,functions.messages.ReadReactionsRequest):
            self.assertEqual(peer_id(req.peer),mmid)
            self.assertIsNone(req.top_msg_id)
            uid=peer_id(req.saved_peer_id)
            writes.append(req)
            dialogs[uid].unread_reactions_count=0
            return types.messages.AffectedHistory(2,1,0)
        if isinstance(req,functions.messages.ReadSavedHistoryRequest):
            writes.append(req)
            if mode=="lost":
                raise ConnectionError()
            if mode!="unchanged":
                dialogs[peer_id(req.peer)].read_inbox_max_id=req.max_id
            return True
        raise AssertionError(type(req))
    self.client.side_effect=native
    assoc=await self.core.dispatch("peer_associate",{**ACCOUNT,"marked_id":mmid})
    self.assertTrue(assoc["ok"],assoc)
    return assoc["result"]["target"],mmid,channel,mono,users,dialogs,writes,calls,enable
