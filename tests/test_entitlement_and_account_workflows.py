# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Account entitlement, Business links and native media settings via Core."""
import copy
import json
import unittest
from datetime import datetime, timezone

from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from telyx.native_entitlements import ENTITLEMENT_READS
from telyx.native_dialogs import ALERT_COUNTERS, ALERT_REQUESTS
import fixture_peers as context

ACCOUNT={"network":"main","account":"alice"}
STAMP=datetime(2026,12,3,tzinfo=timezone.utc)
HUMAN=context.HUMAN.id
OTHER=context.OTHER_CHANNEL
OTHER_ID=peer_id(OTHER)


class NativeAccountWorkflows(context.ContextFixture, unittest.IsolatedAsyncioTestCase):

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    def fixture(self):
        self.grant()
        user=types.User(101,is_self=True,access_hash=123,premium=False)
        state={"links":{},"next":0,"lost":False,"effect":False,"wrong_ack":False,
               "bad_page":False,"bad_identity":False,"absent_vector":False,"stuck_cursor":False,
               "defaults":{c:types.AutoSaveSettings(photos=True,videos=True,video_max_size=4096)
                           for c in ("users","chats","broadcasts")},
               "exceptions":{HUMAN:types.AutoSaveSettings(photos=False),OTHER_ID:types.AutoSaveSettings(videos=True)}}
        calls=[]
        writes=[]
        doc=types.Document(45,99,b"private-file-reference",STAMP,"audio/ogg",12,2,
                           [types.DocumentAttributeAudio(3)])
        promo=types.help.PremiumPromo("Fixture",[],[],[],
                [types.PremiumSubscriptionOption(1,"USD",499,"https://t.me/payment-private",
                                               transaction="private-premium-receipt")],[user])
        tx=types.StarsTransaction("private-tx",types.StarsAmount(-3,-250000000),STAMP,
                types.StarsTransactionPeer(types.PeerUser(HUMAN)),transaction_url="https://example.test/private",
                bot_payload=b"private-payload",starref_peer=types.PeerChannel(OTHER.id))
        refund=types.StarsTransaction("private-tx",types.StarsAmount(3,250000000),STAMP,
                types.StarsTransactionPeer(types.PeerUser(HUMAN)),refund=True)
        sub=types.StarsSubscription("private-sub",types.PeerUser(HUMAN),STAMP,
                types.StarsSubscriptionPricing(2592000,50),canceled=True,
                chat_invite_hash="private-invite",invoice_slug="private-invoice")
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.messages.GetAvailableEffectsRequest):
                self.assertEqual(req.hash,0)
                return types.messages.AvailableEffects(1,[
                    types.AvailableEffect(5107584321108051014,"fixture",123,premium_required=False)],[])
            if isinstance(req,functions.users.GetUsersRequest):
                self.assertIsInstance(req.id[0],types.InputUserSelf)
                return [types.User(404)] if state["bad_identity"] else [user]
            if isinstance(req,functions.help.GetAppConfigRequest):
                return types.help.AppConfig(9,types.JsonObject([
                    types.JsonObjectValue("premium_purchase_blocked",types.JsonBool(False)),
                    types.JsonObjectValue("premium_promo_order",types.JsonArray([types.JsonString("business")])),
                    types.JsonObjectValue("channels_limit_premium",types.JsonNumber(1000)),
                    types.JsonObjectValue("premium_invoice_slug",types.JsonString("private-invoice"))]))
            if isinstance(req,functions.help.GetPremiumPromoRequest):
                return promo
            if isinstance(req,functions.payments.GetStarsStatusRequest):
                self.assertIsInstance(req.peer,types.InputPeerSelf)
                return types.payments.StarsStatus(types.StarsAmount(19,750000000),[],[],history=[tx])
            if isinstance(req,functions.payments.GetStarsTransactionsRequest):
                self.assertIsInstance(req.peer,types.InputPeerSelf)
                self.assertFalse(bool(req.inbound) and bool(req.outbound))
                result=[tx,refund] if not req.offset else []
                if state["bad_page"]:
                    result=[tx,tx]
                return types.payments.StarsStatus(types.StarsAmount(19,750000000),[],[],
                    history=None if state["absent_vector"] else result,
                    next_offset=req.offset if state["stuck_cursor"] else ("next-page" if not req.offset else None))
            if isinstance(req,functions.payments.GetStarsSubscriptionsRequest):
                return types.payments.StarsStatus(types.StarsAmount(19,750000000),[],[],
                    subscriptions=[sub],subscriptions_missing_balance=4)
            if isinstance(req,functions.payments.GetStarsTopupOptionsRequest):
                return [types.StarsTopupOption(100,"USD",200,store_product="private-product")]
            if isinstance(req,functions.payments.GetPremiumGiftCodeOptionsRequest):
                return [types.PremiumGiftCodeOption(1,3,"USD",1200)]
            if isinstance(req,functions.payments.GetSavedStarGiftsRequest):
                self.assertIsInstance(req.peer,types.InputPeerSelf)
                self.assertTrue(req.exclude_hosted)
                return types.payments.SavedStarGifts(2,[
                    types.SavedStarGift(STAMP,types.StarGift(12,doc,100,50),msg_id=81,
                        from_id=types.PeerUser(HUMAN),unsaved=True,
                        message=types.TextWithEntities("private-gift-message",[])),
                    types.SavedStarGift(STAMP,types.StarGift(12,doc,100,50),msg_id=82,
                        from_id=types.PeerChannel(OTHER.id))] if not req.offset else [],[],[],
                    next_offset="next-gifts" if not req.offset else None)
            if isinstance(req,functions.payments.GetStarGiftsRequest):
                return types.payments.StarGifts(1,[types.StarGift(12,doc,100,50,limited=True,
                                                               availability_remains=3)],[],[])
            if isinstance(req,functions.account.GetBusinessChatLinksRequest):
                if state["lost"] and state["effect"]:
                    raise ConnectionError()
                return types.account.BusinessChatLinks(copy.deepcopy(list(state["links"].values())),[],[])
            if isinstance(req,functions.account.GetAutoSaveSettingsRequest):
                if state["lost"] and state["effect"]:
                    raise ConnectionError()
                return types.account.AutoSaveSettings(
                    *[copy.deepcopy(state["defaults"][c]) for c in ("users","chats","broadcasts")],
                    [types.AutoSaveException(types.PeerUser(mid) if mid>0 else types.PeerChannel(OTHER.id),
                                             copy.deepcopy(s)) for mid,s in state["exceptions"].items()],[],[])
            if isinstance(req,functions.account.GetSavedRingtonesRequest):
                return types.account.SavedRingtones(4,[doc])
            writes.append(req)
            state["effect"]=True
            if isinstance(req,functions.account.CreateBusinessChatLinkRequest):
                state["next"]+=1
                key="fixture_"+str(state["next"])
                row=types.BusinessChatLink("https://t.me/m/"+key,req.link.message,0,
                                           entities=req.link.entities,title=req.link.title)
                state["links"][key]=row
                return copy.deepcopy(row)
            if isinstance(req,functions.account.EditBusinessChatLinkRequest):
                row=state["links"][req.slug]
                row.message=req.link.message
                row.entities=req.link.entities
                row.title=req.link.title
                ack=copy.deepcopy(row)
                if state["wrong_ack"]:
                    ack.link="https://t.me/m/other"
                return ack
            if isinstance(req,functions.account.DeleteBusinessChatLinkRequest):
                del state["links"][req.slug]
                return True
            if isinstance(req,functions.account.SaveAutoSaveSettingsRequest):
                if req.peer is not None:
                    state["exceptions"][peer_id(req.peer)]=copy.deepcopy(req.settings)
                else:
                    c=next(c for c in state["defaults"] if getattr(req,c))
                    state["defaults"][c]=copy.deepcopy(req.settings)
                return True
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,calls,writes

    async def test_entitlement_and_all_financial_reads_preserve_amounts_and_safe_metadata(self):
        state,calls,writes=self.fixture()
        for method in sorted(ENTITLEMENT_READS):
            result=await self.call(method)
            self.assertTrue(result["ok"],(method,result))
            self.assertNotIn("private-",json.dumps(result))
        self.assertEqual(writes,[])
        catalog=await self.call("account_message_effects_list")
        self.assertEqual(catalog["result"]["effects"][0]["message_effect_id"],"5107584321108051014")
        self.assertFalse(catalog["result"]["effects"][0]["premium_required"])
        result=await self.call("account_entitlements_read")
        self.assertFalse(result["result"]["premium"])
        self.assertEqual(result["result"]["limits"]["channels_limit_premium"],1000)
        result=await self.call("account_stars_balance")
        self.assertEqual(result["result"]["balance"],{"stars":19,"nanos":750000000})
        result=await self.call("account_stars_transactions",direction="outbound",limit=2,ascending=True)
        self.assertTrue(result["ok"],result)
        self.assertTrue(calls[-1].outbound)
        self.assertEqual(result["result"]["transactions"][0]["amount"],{"stars":-3,"nanos":-250000000})
        self.assertEqual(result["result"]["transactions"][0]["transaction_ref"],result["result"]["transactions"][1]["transaction_ref"])
        self.assertFalse(result["result"]["complete"])
        result=await self.call("account_stars_transactions",offset=result["result"]["next_offset"])
        self.assertTrue(result["result"]["complete"])
        self.assertEqual(result["result"]["transactions"],[])
        result=await self.call("account_stars_subscriptions",missing_balance=True)
        self.assertTrue(calls[-1].missing_balance)
        self.assertEqual(result["result"]["subscriptions_missing_balance"],4)
        self.assertTrue(result["result"]["subscriptions"][0]["canceled"])

    async def test_owned_gifts_identity_pagination_and_authority(self):
        state,calls,writes=self.fixture()
        r=await self.call("account_star_gifts_inventory")
        self.assertTrue(r["ok"],r)
        row=r["result"]
        self.assertEqual(row["next_offset"],"next-gifts")
        self.assertEqual([gift["receipt_ref"] for gift in row["gifts"]],["message:81","message:82"])
        self.assertEqual(row["gifts"][0]["gift_id"],row["gifts"][1]["gift_id"])
        self.assertTrue(row["gifts"][0]["hidden_from_profile"])
        self.assertNotIn("private-gift-message",json.dumps(r))
        last=await self.call("account_star_gifts_inventory",offset=row["next_offset"])
        self.assertTrue(last["result"]["complete"])
        self.assertEqual(last["result"]["gifts"],[])
        self.grant("custom_access",methods=["account_star_gifts_inventory"],peer_ids=[HUMAN])
        filtered=await self.call("account_star_gifts_inventory")
        self.assertTrue(filtered["ok"],filtered)
        self.assertTrue(filtered["result"]["peer_selection_partial"])
        self.assertEqual(len(filtered["result"]["gifts"]),1)
        self.assertEqual(filtered["result"]["next_offset"],"next-gifts")
        self.assertEqual(writes,[])

    async def test_native_identity_page_completeness_and_provider_filtering(self):
        state,calls,writes=self.fixture()
        state["bad_identity"]=True
        self.assertFalse((await self.call("account_entitlements_read"))["ok"])
        state["bad_identity"]=False
        state["absent_vector"]=True
        r=await self.call("account_stars_transactions")
        self.assertFalse(r["result"]["complete"])
        self.assertEqual(r["result"]["reason"],"native_vector_absent")
        state["absent_vector"]=False
        state["bad_page"]=True
        self.assertFalse((await self.call("account_stars_transactions"))["ok"])
        state["bad_page"]=False
        state["stuck_cursor"]=True
        r=await self.call("account_stars_transactions",offset="next")
        self.assertFalse(r["result"]["complete"])
        self.assertEqual(r["result"]["reason"],"native_cursor_unchanged")
        self.grant("custom_access",methods=["account_stars_transactions","account_stars_subscriptions",
                   "account_autosave_read"],peer_ids=[HUMAN])
        r=await self.call("account_stars_transactions")
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["peer_selection_partial"])
        self.assertEqual(len(r["result"]["transactions"]),1) # affiliate peer outside the grant
        r=await self.call("account_autosave_read")
        self.assertEqual([row["marked_id"] for row in r["result"]["exceptions"]],[HUMAN])
        self.assertTrue(r["result"]["peer_selection_partial"])
        self.assertEqual(writes,[])

    async def test_business_link_lifecycle_replay_and_no_resolve_side_effect(self):
        state,calls,writes=self.fixture()
        args={"operation_id":"create","title":"Fixture","text":"Hello",
              "entities":[{"kind":"MessageEntityBold","offset":0,"length":5}]}
        result=await self.call("business_chat_link_create",**args)
        self.assertTrue(result["ok"],result)
        key=result["result"]["link_ref"]
        self.assertEqual(await self.call("business_chat_link_create",**args),result)
        self.assertEqual(len(writes),1)
        listing=await self.call("business_chat_links_list")
        self.assertNotIn("https://t.me/m/",json.dumps(listing))
        result=await self.call("business_chat_link_read",link_ref=key)
        self.assertEqual(result["result"]["link"],"https://t.me/m/fixture_1")
        r=await self.call("business_chat_link_edit",operation_id="edit",link_ref=key,text="Edited")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["entities"],[])
        r=await self.call("business_chat_link_delete",operation_id="delete",link_ref=key)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["absence_confirmed"])
        self.assertEqual(await self.call("business_chat_link_delete",operation_id="delete",link_ref=key),r)
        self.assertEqual(len(writes),3)
        self.assertFalse(any(isinstance(c,functions.account.ResolveBusinessChatLinkRequest) for c in calls))

    async def test_business_link_uncertain_readback_is_not_repeated(self):
        state,calls,writes=self.fixture()
        state["lost"]=True
        args={"operation_id":"lost-create","text":"Fixture"}
        r=await self.call("business_chat_link_create",**args)
        self.assertFalse(r["ok"],r)
        self.assertEqual(r["outcome"],"outcome_unknown")
        self.assertEqual(await self.call("business_chat_link_create",**args),r)
        self.assertEqual(len(writes),1)
        state["lost"]=False
        r=await self.call("business_chat_links_list")
        key=r["result"]["links"][0]["link_ref"]
        state["wrong_ack"]=True
        args={"operation_id":"wrong-edit","link_ref":key,"text":"Changed"}
        r=await self.call("business_chat_link_edit",**args)
        self.assertEqual(r["outcome"],"outcome_unknown")
        self.assertEqual(await self.call("business_chat_link_edit",**args),r)
        self.assertEqual(len(writes),2)
        self.grant("read_only")
        r=await self.call("business_chat_link_delete",operation_id="denied",link_ref=key)
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.assertEqual(len(writes),2)

    async def test_autosave_category_peer_patch_and_ringtones(self):
        state,calls,writes=self.fixture()
        r=await self.call("account_autosave_read")
        self.assertTrue(r["ok"],r)
        before=r["result"]
        args={"operation_id":"save","category":"users","value":{"photos":False}}
        r=await self.call("account_autosave_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["video_max_size"],4096)
        self.assertEqual(await self.call("account_autosave_set",**args),r)
        r=await self.call("account_autosave_set",operation_id="peer",marked_id=HUMAN,value={"videos":True})
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["photos"])
        after=(await self.call("account_autosave_read"))["result"]
        self.assertEqual(after["categories"]["chats"],before["categories"]["chats"])
        self.assertEqual(after["exceptions"][1],before["exceptions"][1])
        r=await self.call("account_ringtones_list")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["ringtones"],[{"document_id":45,"mime_type":"audio/ogg","size":12,"duration_seconds":3}])
        self.assertEqual(len(writes),2)
        self.grant("custom_access",methods=["account_autosave_set"],peer_ids=[HUMAN])
        r=await self.call("account_autosave_set",operation_id="denied",marked_id=OTHER_ID,value={"photos":True})
        self.assertFalse(r["ok"],r)
        self.assertEqual(len(writes),2)

    async def test_autosave_new_peer_preserves_category_baseline_and_unknown_replay(self):
        state,calls,writes=self.fixture()
        state["exceptions"].pop(HUMAN)
        args={"operation_id":"new-peer","marked_id":HUMAN,"value":{"photos":False}}
        r=await self.call("account_autosave_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["videos"])
        self.assertEqual(r["result"]["video_max_size"],4096)
        state["effect"]=False
        state["lost"]=True
        args={"operation_id":"lost","category":"chats","value":{"videos":False}}
        r=await self.call("account_autosave_set",**args)
        self.assertEqual(r["outcome"],"outcome_unknown")
        self.assertEqual(await self.call("account_autosave_set",**args),r)
        self.assertEqual(len(writes),2)

    async def test_composed_native_account_journey(self):
        state,calls,writes=self.fixture()
        plan={"run_id":"account-inspection","steps":[
            {"id":"entitlement","action":"account_entitlements_read","scope":ACCOUNT,"args":{}},
            {"id":"balance","action":"account_stars_balance","scope":ACCOUNT,"args":{}},
            {"id":"autosave","action":"account_autosave_read","scope":ACCOUNT,"args":{}},
            {"id":"verify","action":"assert","args":{"actual":{"$ref":"balance","path":["result","balance","stars"]},"equals":19}},
        ]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(writes,[])


class NativeAlertTests(context.ContextFixture, unittest.IsolatedAsyncioTestCase):

    def fixture(self,mode="normal"):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        peer=types.PeerChannel(context.SUPERGROUP.id)
        counters={kind:2 for kind in ALERT_COUNTERS}
        topics={tid:types.ForumTopic(tid,STAMP,peer,"Fixture",0,20,5,6,3,2,2,2,
                          types.PeerUser(101),types.PeerNotifySettings()) for tid in (2,3)}
        writes=[]
        async def native(req):
            bytes(req)
            if isinstance(req,functions.messages.GetPeerDialogsRequest):
                d=types.Dialog(peer,20,5,6,3,*[counters[k] for k in ALERT_COUNTERS],types.PeerNotifySettings())
                return types.messages.PeerDialogs([d],[],[],[],types.updates.State(0,0,STAMP,0,0))
            if isinstance(req,functions.messages.GetForumTopicsByIDRequest):
                return types.messages.ForumTopics(1,[topics[req.topics[0]]],[],[],[],0)
            kind=next(k for k,v in ALERT_REQUESTS.items() if isinstance(req,v))
            self.assertEqual(peer_id(req.peer),peer_id(context.SUPERGROUP))
            writes.append(req)
            if mode=="later_rejected" and len(writes)==2:
                raise errors.PeerIdInvalidError(None)
            if mode=="stuck":
                return types.messages.AffectedHistory(0,0,1)
            if req.top_msg_id is not None:
                topic=topics[req.top_msg_id]
                count=max(0,getattr(topic,ALERT_COUNTERS[kind])-1)
                setattr(topic,ALERT_COUNTERS[kind],count)
            else:
                counters[kind]=max(0,counters[kind]-1)
                count=counters[kind]
            return types.messages.AffectedHistory(0,0,count)
        self.client.side_effect=native
        return counters,topics,writes

    async def test_dialog_and_forum_alerts_exact_scope_and_continuation(self):
        counters,topics,writes=self.fixture()
        for kind in ALERT_COUNTERS:
            args={"operation_id":"dialog-"+kind,"kind":kind}
            r=await self.call("supergroup","dialog_alerts_read",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["acknowledged_pages"],2)
            self.assertEqual(await self.call("supergroup","dialog_alerts_read",**args),r)
            self.assertEqual(counters[kind],0)
            self.assertEqual(getattr(topics[2],ALERT_COUNTERS[kind]),2)
            args={"operation_id":"topic-"+kind,"topic_id":2,"kind":kind}
            r=await self.call("supergroup","topic_alerts_read",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["acknowledged_pages"],2)
            self.assertEqual(getattr(topics[2],ALERT_COUNTERS[kind]),0)
            self.assertEqual(getattr(topics[3],ALERT_COUNTERS[kind]),2)
        self.assertEqual(len(writes),12)
        r=await self.call("supergroup","dialog_alerts_read",operation_id="noop",kind="poll_votes")
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),12)

    async def test_alert_partial_failure_and_stuck_cursor_remain_unknown(self):
        for mode in ("later_rejected","stuck"):
            _,_,writes=self.fixture(mode)
            args={"operation_id":mode,"kind":"mentions","topic_id":2}
            r=await self.call("supergroup","topic_alerts_read",**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertEqual(await self.call("supergroup","topic_alerts_read",**args),r)
            self.assertEqual(len(writes),2)
