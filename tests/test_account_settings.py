# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native account settings and ordered privacy rules through actual Core."""
import copy
import unittest
from datetime import datetime,timezone

from telethon import errors,functions,types
from telyx.config import AccountAccess
from telyx.core import Core
from telyx.native_account_settings import PRIVACY_KEYS,_OUTPUT_RULES,_INPUT_RULES
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,NativeContextSession,HUMAN,GROUP,CHANNEL,SUPERGROUP

ACCOUNT={"network":"main","account":"alice"}
NOW=datetime(2026,12,3,tzinfo=timezone.utc)
CID=peer_id(CHANNEL)
GID=peer_id(GROUP)
SID=peer_id(SUPERGROUP)


class AccountSettingsTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    def fixture(self,mode="normal"):
        self.grant()
        state={"rules":{type(cls()):[types.PrivacyValueAllowContacts()] for cls in PRIVACY_KEYS.values()},
               "global":types.GlobalPrivacySettings(hide_read_marks=True,
                            noncontact_peers_paid_stars=10,
                            disallowed_gifts=types.DisallowedGiftsSettings(disallow_unique_stargifts=True)),
               "notify":{cls:types.PeerNotifySettings(show_previews=True,silent=False,
                      ios_sound=types.NotificationSoundLocal("iOS","fixture-ios"),
                      android_sound=types.NotificationSoundLocal("Android","fixture-android"),
                      other_sound=types.NotificationSoundDefault(),
                      stories_other_sound=types.NotificationSoundNone())
                      for cls in (types.InputNotifyUsers,types.InputNotifyChats,types.InputNotifyBroadcasts)},
               "signup":False,"history":0,"ttl":180,"session_ttl":90,
               "editable":"fixture_primary","collectibles":{"fixture_collect":True,"fixture_disabled":False},
               "order":["fixture_primary","fixture_collect"],"contacts":{HUMAN.id:True,505:False}}
        writes=[]
        calls=[]
        def user():
            rows=[types.Username(name,editable=name==state["editable"],active=True)
                  for name in state["order"]]
            rows.extend(types.Username(name,active=False) for name,active in state["collectibles"].items() if not active)
            return types.User(101,is_self=True,usernames=rows,first_name="Fixture",
                              access_hash=77,phone="fixture-private-phone")
        def privacy(key):
            chats=[copy.deepcopy(GROUP),copy.deepcopy(SUPERGROUP)]
            if mode=="ambiguous":
                chats.append(types.Channel(GROUP.id,"Ambiguous",types.ChatPhotoEmpty(),NOW,
                                           megagroup=True,access_hash=501))
            if mode=="missing":
                chats=[]
            return types.account.PrivacyRules(copy.deepcopy(state["rules"][type(key)]),chats,[copy.deepcopy(HUMAN)])
        def convert(rule):
            kind=next(name for name,cls in _INPUT_RULES.items() if type(rule) is cls)
            cls=next(cls for cls,name in _OUTPUT_RULES.items() if name==kind)
            if hasattr(rule,"users"):
                return cls([101 if isinstance(u,types.InputUserSelf) else peer_id(u) for u in rule.users])
            if hasattr(rule,"chats"):
                return cls(rule.chats)
            return cls()
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.account.GetPrivacyRequest):
                if writes and mode=="lost_readback":
                    raise ConnectionError()
                return privacy(req.key)
            if isinstance(req,functions.account.GetGlobalPrivacySettingsRequest):
                return copy.deepcopy(state["global"])
            if isinstance(req,functions.account.GetNotifySettingsRequest):
                return copy.deepcopy(state["notify"][type(req.peer)])
            if isinstance(req,functions.account.GetContactSignUpNotificationRequest):
                return state["signup"]
            if isinstance(req,functions.messages.GetDefaultHistoryTTLRequest):
                return types.DefaultHistoryTTL(state["history"])
            if isinstance(req,functions.account.GetAccountTTLRequest):
                return types.AccountDaysTTL(state["ttl"])
            if isinstance(req,functions.account.GetAuthorizationsRequest):
                return types.account.Authorizations(state["session_ttl"],[])
            if isinstance(req,functions.users.GetUsersRequest):
                self.assertIsInstance(req.id[0],types.InputUserSelf)
                return [types.User(404)] if mode=="wrong_actor" else [user()]
            if isinstance(req,functions.account.CheckUsernameRequest):
                if req.username=="purchase":
                    raise errors.UsernamePurchaseAvailableError(None)
                if req.username=="occupied":
                    raise errors.UsernameOccupiedError(None)
                return req.username!="unavailable"
            if isinstance(req,functions.contacts.GetContactsRequest):
                rows=[types.User(mid,first_name="Fixture",close_friend=flag,access_hash=mid+100,
                                 phone="private-contact-phone") for mid,flag in state["contacts"].items()]
                return types.contacts.Contacts([types.Contact(mid,False) for mid in state["contacts"]],0,rows)
            writes.append(req)
            if mode=="lost":
                raise ConnectionError()
            if isinstance(req,functions.account.SetPrivacyRequest):
                if mode!="unchanged":
                    state["rules"][type(req.key)]=[convert(rule) for rule in req.rules]
                    if mode=="reorder":
                        state["rules"][type(req.key)].reverse()
                return privacy(req.key)
            if isinstance(req,functions.account.SetGlobalPrivacySettingsRequest):
                if mode!="unchanged":
                    state["global"]=copy.deepcopy(req.settings)
                return copy.deepcopy(state["global"])
            if isinstance(req,functions.account.UpdateNotifySettingsRequest):
                current=state["notify"][type(req.peer)]
                for field in ("show_previews","silent","mute_until","stories_muted","stories_hide_sender"):
                    setattr(current,field,getattr(req.settings,field))
                current.other_sound=req.settings.sound
                current.stories_other_sound=req.settings.stories_sound
                return True
            if isinstance(req,functions.account.SetContactSignUpNotificationRequest):
                state["signup"]=req.silent
            elif isinstance(req,functions.messages.SetDefaultHistoryTTLRequest):
                state["history"]=req.period
            elif isinstance(req,functions.account.SetAccountTTLRequest):
                state["ttl"]=req.ttl.days
            elif isinstance(req,functions.account.SetAuthorizationTTLRequest):
                state["session_ttl"]=req.authorization_ttl_days
            elif isinstance(req,functions.account.UpdateUsernameRequest):
                old=state["editable"]
                if old in state["order"]:
                    state["order"].remove(old)
                state["editable"]=req.username or None
                if req.username:
                    state["order"].insert(0,req.username)
                return user()
            elif isinstance(req,functions.account.ToggleUsernameRequest):
                state["collectibles"][req.username]=req.active
                if req.active:
                    state["order"].append(req.username)
                elif req.username in state["order"]:
                    state["order"].remove(req.username)
            elif isinstance(req,functions.account.ReorderUsernamesRequest):
                state["order"]=list(req.order)
            elif isinstance(req,functions.contacts.EditCloseFriendsRequest):
                for mid in state["contacts"]:
                    state["contacts"][mid]=mid in req.id
            else:
                raise AssertionError(type(req))
            return True
        self.client.side_effect=native
        return state,writes,calls

    async def test_privacy_all_keys_ordered_rules_and_exact_native_refs(self):
        state,writes,calls=self.fixture()
        for key in PRIVACY_KEYS:
            r=await self.call("account_privacy_read",key=key)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["rules"],[{"kind":"allow_contacts"}])
        rules=[{"kind":"allow_users","peer_ids":[HUMAN.id]},
               {"kind":"disallow_chat_participants","peer_ids":[GID,SID]},
               {"kind":"allow_contacts"}]
        args={"operation_id":"privacy","key":"phone_number","rules":rules}
        r=await self.call("account_privacy_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["rules"],rules)
        self.assertEqual(writes[0].rules[1].chats,[GROUP.id,SUPERGROUP.id])
        self.assertEqual(peer_id(writes[0].rules[0].users[0]),HUMAN.id)
        self.assertEqual(await self.call("account_privacy_set",**args),r)
        r=await self.call("account_privacy_set",**{**args,"operation_id":"same"})
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),1)
        # Telegram's raw chat-participant vector cannot encode two distinct
        # namespaces with the same raw ID. No request is sent for ambiguity.
        r=await self.call("account_privacy_set",operation_id="collision",key="phone_number",
                          rules=[{"kind":"allow_chat_participants","peer_ids":[GID,CID]}])
        self.assertEqual(r["error"]["kind"],"privacy_rule_namespace_ambiguous")
        self.assertEqual(len(writes),1)

    async def test_privacy_projection_grant_and_unknown_chat_namespaces(self):
        for mode in ("missing","ambiguous"):
            state,writes,_=self.fixture(mode)
            state["rules"][types.InputPrivacyKeyChatInvite]=[types.PrivacyValueAllowChatParticipants([GROUP.id])]
            r=await self.call("account_privacy_read",key="chat_invite")
            self.assertTrue(r["ok"],r)
            self.assertFalse(r["result"]["complete"])
            self.assertEqual(r["result"]["rules"][0]["unresolved_peer_count"],1)
            r=await self.call("account_privacy_set",operation_id=mode,key="chat_invite",rules=[{"kind":"allow_all"}])
            self.assertFalse(r["ok"],r)
            self.assertEqual(writes,[])
        state,writes,_=self.fixture()
        state["rules"][types.InputPrivacyKeyChatInvite]=[
            types.PrivacyValueAllowUsers([HUMAN.id,505]),types.PrivacyValueDisallowAll()]
        self.grant("custom_access",methods=["account_privacy_read","account_privacy_set"],
                   peer_ids=[HUMAN.id])
        r=await self.call("account_privacy_read",key="chat_invite")
        self.assertEqual(r["result"]["rules"][0]["peer_ids"],[HUMAN.id])
        self.assertTrue(r["result"]["peer_selection_partial"])
        r=await self.call("account_privacy_set",operation_id="outside",key="chat_invite",
                          rules=[{"kind":"allow_contacts"}])
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])

    async def test_privacy_readback_replay_and_removed_peer_evidence(self):
        for mode in ("lost_readback","reorder","unchanged","lost"):
            state,writes,_=self.fixture(mode)
            state["rules"][types.InputPrivacyKeyChatInvite]=[types.PrivacyValueDisallowUsers([505]),
                                                           types.PrivacyValueAllowContacts()]
            args={"operation_id":mode,"key":"chat_invite",
                  "rules":[{"kind":"allow_users","peer_ids":[HUMAN.id]},{"kind":"disallow_all"}]}
            r=await self.call("account_privacy_set",**args)
            self.assertEqual(r["outcome"],"outcome_unknown",r)
            self.assertEqual(r["progress"]["affected_peer_ids"],sorted([505,HUMAN.id]))
            self.assertEqual(await self.call("account_privacy_set",**args),r)
            self.assertEqual(len(writes),1)
        await self.core.close()
        self.core=Core(self.state,adapter=NativeContextSession)
        self.client=self.core.sessions["alice"].fake
        self.grant("custom_access",methods=["account_operation","account_operation_list"],peer_ids=[HUMAN.id])
        r=await self.call("account_operation",operation_id="lost")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("account_operation_list"))["result"]["operations"],[])
        self.client.assert_not_awaited()

    async def test_global_patch_preserves_omissions_and_no_purchase(self):
        state,writes,_=self.fixture()
        r=await self.call("account_global_privacy_set",operation_id="global",
                          keep_archived_folders=True,disallowed_gifts={"disallow_premium_gifts":True})
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["hide_read_marks"])
        self.assertEqual(r["result"]["noncontact_peers_paid_stars"],10)
        self.assertTrue(r["result"]["disallowed_gifts"]["disallow_unique_stargifts"])
        self.assertTrue(r["result"]["disallowed_gifts"]["disallow_premium_gifts"])
        self.assertEqual(len(writes),1)
        self.assertIsInstance(writes[0],functions.account.SetGlobalPrivacySettingsRequest)

    async def test_notification_defaults_and_native_duration_fields(self):
        state,writes,_=self.fixture()
        for category in ("users","chats","broadcasts"):
            before=await self.call("account_notification_read",category=category)
            r=await self.call("account_notification_set",operation_id=category,category=category,
                              value={"silent":True,"mute_until":"forever"})
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["notifications"]["mute_until"],2147483647)
            self.assertEqual(r["result"]["notification_sound_fingerprints"],
                             before["result"]["notification_sound_fingerprints"])
            self.assertTrue(r["result"]["notifications"]["show_previews"])
        for i,(field,value) in enumerate((("contact_signup_silent",True),
                  ("default_history_ttl_seconds",86400),("account_ttl_days",365),("authorization_ttl_days",180))):
            args={"operation_id":f"pref-{i}","field":field,"value":value}
            r=await self.call("account_preference_set",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["value"],value)
            self.assertEqual((await self.call("account_preference_read",field=field))["result"]["value"],value)
            self.assertEqual(await self.call("account_preference_set",**args),r)
        self.assertEqual(len(writes),7)

    async def test_username_edit_collectible_toggle_order_check_and_remove(self):
        state,writes,_=self.fixture()
        r=await self.call("account_usernames_read")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["editable_username"],"fixture_primary")
        self.assertNotIn("fixture-private-phone",str(r))
        for name,expected in (("available","available"),("occupied","occupied"),("purchase","purchase_available")):
            r=await self.call("account_username_check",username=name)
            self.assertEqual(r["result"]["state"],expected)
        r=await self.call("account_username_toggle",operation_id="toggle",username="@fixture_disabled",active=True)
        self.assertTrue(r["ok"],r)
        r=await self.call("account_username_order",operation_id="order",
            order=["fixture_disabled","fixture_collect","fixture_primary"])
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["primary_username"],"fixture_disabled")
        r=await self.call("account_username_set",operation_id="set",username="@renamed")
        self.assertTrue(r["ok"],r)
        r=await self.call("account_username_set",operation_id="remove",username="")
        self.assertTrue(r["ok"],r)
        self.assertIsNone(r["result"]["editable_username"])
        self.assertEqual(set(r["result"]["active_usernames"]),{"fixture_collect","fixture_disabled"})
        self.assertEqual(len(writes),4)
        r=await self.call("account_username_order",operation_id="incomplete",order=["fixture_collect"])
        self.assertFalse(r["ok"],r)
        self.assertEqual(len(writes),4)

    async def test_close_friends_contact_flags_and_scenario(self):
        state,writes,_=self.fixture()
        r=await self.call("close_friends_read")
        self.assertEqual([row["marked_id"] for row in r["result"]["peers"]],[HUMAN.id])
        self.assertNotIn("private-contact-phone",str(r))
        plan={"run_id":"privacy-settings","steps":[
             {"id":"set","action":"close_friends_set","scope":ACCOUNT,"args":{"peer_ids":[505]}},
             {"id":"read","action":"close_friends_read","scope":ACCOUNT},
             {"id":"assert","action":"assert","args":{"actual":{"$ref":"read","path":["result","peers",0,"marked_id"]},"equals":505}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(state["contacts"],{HUMAN.id:False,505:True})
        self.assertEqual(len(writes),1)
        self.grant("custom_access",methods=["close_friends_set"],peer_ids=[HUMAN.id])
        r=await self.call("close_friends_set",operation_id="remove-ungranted",peer_ids=[HUMAN.id])
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(len(writes),1)

    async def test_read_only_wrong_actor_and_strict_invalid_inputs(self):
        _,writes,_=self.fixture("wrong_actor")
        r=await self.call("account_usernames_read")
        self.assertEqual(r["error"]["kind"],"account_identity_changed")
        self.grant("read_only")
        r=await self.call("account_global_privacy_set",operation_id="denied",hide_read_marks=False)
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.grant()
        for method,args in (("account_privacy_set",{"key":"phone_number","rules":[{"kind":"allow_users","peer_ids":[CID]}]}),
            ("account_preference_set",{"field":"contact_signup_silent","value":1}),
            ("account_notification_set",{"category":"users","value":{"silent":"true"}}),
            ("account_username_set",{"username":"https://t.me/fixture"})):
            r=await self.call(method,operation_id=method,**args)
            self.assertEqual(r["error"]["kind"],"invalid_request",r)
        self.assertEqual(writes,[])


del ContextTests
