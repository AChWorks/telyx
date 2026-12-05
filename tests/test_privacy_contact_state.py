# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Account consent, contact requirements and exact peer settings through Core."""
import copy
import unittest
from datetime import datetime,timezone

from telethon import errors,functions,types
from telyx.config import AccountAccess
from telyx.native_updates import normalize
from telyx.peers import peer_id
import test_peer_contexts as ctx

ACCOUNT={"network":"main","account":"alice"}
MID=ctx.HUMAN.id
ACTOR=ctx.SELF.id
GID=peer_id(ctx.GROUP)
NOW=datetime(2026,12,4,tzinfo=timezone.utc)


class PrivacyContactTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ctx.ContextTests.asyncSetUp
    asyncTearDown=ctx.ContextTests.asyncTearDown

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    def fixture(self):
        self.grant()
        user=copy.deepcopy(ctx.HUMAN)
        user.phone="private-phone-fixture"
        user.verified=True
        settings=types.PeerSettings(report_spam=True,add_contact=True,block_contact=True,
            need_contacts_exception=True,business_bot_id=456,
            business_bot_manage_url="https://example.invalid/private-link-fixture",
            phone_country="XX",geo_distance=123)
        state={"ids":[MID,0,0,MID,ACTOR],
               "statuses":[types.ContactStatus(MID,types.UserStatusRecently()),
                           types.ContactStatus(ACTOR,types.UserStatusOffline(NOW)),
                           types.ContactStatus(555,types.UserStatusEmpty())],
               "requirements":[types.RequirementToContactPremium(),types.RequirementToContactPaidMessages(123)],
               "content":types.account.ContentSettings(sensitive_enabled=False,sensitive_can_change=True),
               "terms":types.help.TermsOfServiceUpdateEmpty(NOW),
               "paid":types.PaidReactionPrivacyPeer(types.InputPeerChannel(ctx.CHANNEL.id,999)),
               "settings":settings,"translations":False,"ttl":0,"fault":None}
        calls,writes=[],[]
        async def native(req):
            calls.append(req)
            bytes(req)
            fault=state["fault"]
            if isinstance(req,functions.contacts.GetContactIDsRequest):
                self.assertEqual(req.hash,0)
                return list(state["ids"])
            if isinstance(req,functions.contacts.GetStatusesRequest):
                return copy.deepcopy(state["statuses"])
            if isinstance(req,functions.users.GetRequirementsToContactRequest):
                self.assertEqual(peer_id(req.id[0]),MID)
                self.assertIsInstance(req.id[1],types.InputUserSelf)
                return copy.deepcopy(state["requirements"])
            if isinstance(req,functions.account.GetContentSettingsRequest):
                return state["content"]
            if isinstance(req,functions.help.GetTermsOfServiceUpdateRequest):
                return state["terms"]
            if isinstance(req,functions.messages.GetPaidReactionPrivacyRequest):
                u=types.UpdatePaidReactionPrivacy(state["paid"])
                if fault=="missing_privacy":
                    return types.Updates([],[],[],NOW,0)
                if fault=="duplicate_privacy":
                    return types.Updates([u,u],[],[],NOW,0)
                return types.UpdateShort(u,NOW)
            if isinstance(req,functions.users.GetFullUserRequest):
                self.assertEqual(peer_id(req.id),MID)
                if writes and fault=="lost_readback":
                    raise ConnectionError()
                full=types.UserFull(MID,copy.deepcopy(settings),types.PeerNotifySettings(),0,
                    noforwards_peer_enabled=True,phone_calls_private=True,unofficial_security_risk=True,
                    ttl_period=state["ttl"],translations_disabled=state["translations"])
                if fault=="wrong_user":
                    full.id=999
                return types.users.UserFull(full,[],[copy.deepcopy(user)])
            if isinstance(req,functions.messages.GetPeerSettingsRequest):
                self.assertEqual(peer_id(req.peer),GID)
                return types.messages.PeerSettings(types.PeerSettings(invite_members=True),[ctx.GROUP],[])
            writes.append(req)
            self.assertEqual(peer_id(req.peer),MID)
            if fault=="rejected":
                raise errors.PeerIdInvalidError(req)
            if isinstance(req,functions.messages.TogglePeerTranslationsRequest):
                if fault!="unchanged":
                    state["translations"]=bool(req.disabled)
                return fault!="wrong_ack"
            if isinstance(req,functions.messages.SetHistoryTTLRequest):
                if fault!="unchanged":
                    state["ttl"]=req.period
                return True if fault=="wrong_ack" else types.Updates([],[],[],NOW,0)
            if isinstance(req,functions.messages.HidePeerSettingsBarRequest):
                if fault!="unchanged":
                    for key in ("report_spam","add_contact","block_contact","share_contact","need_contacts_exception"):
                        setattr(settings,key,False)
                return True
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,calls,writes

    async def test_native_contact_id_vector_and_scope(self):
        state,calls,writes=self.fixture()
        r=await self.call("contacts_ids_read")
        self.assertEqual(r["result"]["peers"],[{"marked_id":MID,"entry_count":2},{"marked_id":ACTOR,"entry_count":1}])
        self.assertEqual(r["result"]["unresolved_entry_count"],2)
        self.assertEqual(r["result"]["entry_count"],5)
        self.grant("custom_access",methods=["contacts_ids_read"],peer_ids=[MID])
        r=await self.call("contacts_ids_read")
        self.assertEqual(r["result"]["peers"],[{"marked_id":MID,"entry_count":2}])
        self.assertTrue(r["result"]["peer_selection_partial"])
        state["ids"]=[-1]
        r=await self.call("contacts_ids_read")
        self.assertEqual(r["error"]["kind"],"contact_id_inventory_unavailable")
        self.assertFalse(writes)

    async def test_accessible_contact_statuses_unknown_and_approximate(self):
        state,calls,writes=self.fixture()
        r=await self.call("contacts_statuses_read")
        self.assertEqual(r["result"]["coverage"],"provider_accessible_contacts")
        self.assertEqual([v["status"] for v in r["result"]["peers"]],["recently","offline","unknown"])
        self.assertNotIn("was_online",r["result"]["peers"][0])
        self.assertEqual(r["result"]["peers"][1]["was_online"],NOW.isoformat())
        self.grant("custom_access",methods=["contacts_statuses_read"],peer_ids=[MID])
        r=await self.call("contacts_statuses_read")
        self.assertEqual(r["result"]["peers"],[{"marked_id":MID,"status":"recently"}])
        self.assertTrue(r["result"]["peer_selection_partial"])
        state["statuses"].append(state["statuses"][0])
        r=await self.call("contacts_statuses_read")
        self.assertEqual(r["error"]["kind"],"contact_status_identity_unconfirmed")
        self.assertFalse(writes)

    async def test_requirements_order_explicit_grant_and_no_delivery(self):
        state,calls,writes=self.fixture()
        args={"peer_ids":[MID,ACTOR]}
        self.grant("custom_access",methods=["contact_requirements_read"],peer_ids=[MID])
        denied=await self.call("contact_requirements_read",**args)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertFalse(calls)
        self.grant("full_management")
        r=await self.call("contact_requirements_read",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["peers"],[
            {"marked_id":MID,"requirement":{"kind":"premium"}},
            {"marked_id":ACTOR,"requirement":{"kind":"paid_messages","stars":123}}])
        self.assertFalse(r["result"]["message_delivery_verified"])
        state["requirements"]=[types.RequirementToContactEmpty(),types.RequirementToContactEmpty()]
        r=await self.call("contact_requirements_read",**args)
        self.assertEqual(r["result"]["peers"][0]["requirement"],{"kind":"none"})
        state["requirements"]=[types.RequirementToContactEmpty()]
        r=await self.call("contact_requirements_read",**args)
        self.assertEqual(r["error"]["kind"],"contact_requirements_correlation_unconfirmed")
        r=await self.call("contact_requirements_read",peer_ids=[MID,MID])
        self.assertFalse(r["ok"])
        self.assertFalse(writes)

    async def test_content_policy_and_terms_no_implicit_consent(self):
        state,calls,writes=self.fixture()
        r=await self.call("account_content_policy_read")
        self.assertEqual(r["result"]["sensitive_enabled"],False)
        self.assertEqual(r["result"]["sensitive_can_change"],True)
        r=await self.call("account_terms_read")
        self.assertFalse(r["result"]["pending"])
        state["terms"]=types.help.TermsOfServiceUpdate(NOW,types.help.TermsOfService(
            types.DataJSON("private-native-terms-selector"),"Fixture terms",[],popup=True,min_age_confirm=18))
        r=await self.call("account_terms_read")
        self.assertTrue(r["result"]["pending"],r)
        self.assertEqual(r["result"]["text"],"Fixture terms")
        self.assertEqual(r["result"]["min_age_confirm"],18)
        self.assertEqual(len(r["result"]["terms_ref"]),64)
        self.assertNotIn("private-native-terms-selector",str(r))
        self.assertFalse(writes)

    async def test_default_paid_privacy_and_related_authority(self):
        state,calls,writes=self.fixture()
        r=await self.call("account_paid_reaction_privacy_read")
        channel=peer_id(ctx.CHANNEL)
        self.assertEqual(r["result"]["privacy"],{"kind":"peer","marked_id":channel})
        self.grant("custom_access",methods=["account_paid_reaction_privacy_read"],peer_ids=[MID])
        r=await self.call("account_paid_reaction_privacy_read")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.grant("full_management")
        for native,expected in [(types.PaidReactionPrivacyDefault(),"default"),
                                (types.PaidReactionPrivacyAnonymous(),"anonymous"),
                                (types.PaidReactionPrivacyPeer(types.InputPeerSelf()),"peer")]:
            state["paid"]=native
            r=await self.call("account_paid_reaction_privacy_read")
            self.assertEqual(r["result"]["privacy"]["kind"],expected)
            if expected=="peer":
                self.assertEqual(r["result"]["privacy"]["marked_id"],ACTOR)
        for fault in ("missing_privacy","duplicate_privacy"):
            state["fault"]=fault
            r=await self.call("account_paid_reaction_privacy_read")
            self.assertEqual(r["error"]["kind"],"paid_reaction_privacy_snapshot_unavailable")
        self.assertFalse(writes)

    async def test_private_and_group_peer_settings_redaction(self):
        state,calls,writes=self.fixture()
        r=await self.call("dialog_peer_settings_read",target="human")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["marked_id"],MID)
        self.assertTrue(r["result"]["action_bar"]["contact_bar_active"])
        self.assertTrue(r["result"]["action_bar"]["business_managed"])
        self.assertTrue(r["result"]["privacy"]["noforwards_peer_enabled"])
        self.assertFalse(r["result"]["privacy"]["noforwards_my_enabled"])
        self.assertTrue(r["result"]["privacy"]["unofficial_security_risk"])
        self.assertTrue(r["result"]["trust"]["verified"])
        for value in ("private-phone-fixture","private-link-fixture","phone_country","geo_distance","business_bot_id"):
            self.assertNotIn(value,str(r))
        r=await self.call("dialog_peer_settings_read",target="group")
        self.assertTrue(r["result"]["action_bar"]["invite_members"])
        self.assertNotIn("privacy",r["result"])
        state["fault"]="wrong_user"
        r=await self.call("dialog_peer_settings_read",target="human")
        self.assertEqual(r["error"]["kind"],"private_dialog_snapshot_identity_unconfirmed")
        self.assertFalse(writes)

    async def test_private_translation_ttl_replay_and_noop(self):
        state,calls,writes=self.fixture()
        for field,value,prior in (("translations_disabled",True,False),("ttl_period",86400,0)):
            args={"target":"human","operation_id":field,"field":field,"value":value}
            r=await self.call("dialog_private_configure",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["privacy"][field],value)
            self.assertEqual(r["progress"]["prior"],prior)
            self.assertEqual(await self.call("dialog_private_configure",**args),r)
            r=await self.call("dialog_private_configure",**{**args,"operation_id":field+"-noop"})
            self.assertEqual(r["result"]["transition"],"already_in_requested_state")
            r=await self.call("dialog_private_configure",**{**args,"operation_id":field+"-restore","value":prior})
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["privacy"][field],prior)
            self.assertTrue(r["result"]["privacy"]["noforwards_peer_enabled"])
        self.assertEqual(len(writes),4)

    async def test_private_configure_unsupported_peer_and_unknown_effect(self):
        state,calls,writes=self.fixture()
        args={"target":"human","field":"translations_disabled","value":True}
        r=await self.call("dialog_private_configure",**{**args,"target":"group","operation_id":"wrong-kind"})
        self.assertEqual(r["error"]["kind"],"private_dialog_settings_not_applicable")
        for fault in ("unchanged","wrong_ack","lost_readback","rejected"):
            state,calls,writes=self.fixture()
            state["fault"]=fault
            r=await self.call("dialog_private_configure",**args,operation_id=fault)
            self.assertEqual(r["outcome"],"provider_rejected" if fault=="rejected" else "outcome_unknown",r)
            self.assertEqual(await self.call("dialog_private_configure",**args,operation_id=fault),r)
            self.assertEqual(len(writes),1)

    async def test_explicit_contact_bar_dismiss_preserves_unrelated_state(self):
        state,calls,writes=self.fixture()
        args={"target":"human","operation_id":"dismiss"}
        r=await self.call("dialog_contact_bar_dismiss",**args)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["action_bar"]["contact_bar_active"])
        self.assertTrue(r["result"]["action_bar"]["business_managed"])
        self.assertTrue(r["result"]["privacy"]["unofficial_security_risk"])
        self.assertEqual(await self.call("dialog_contact_bar_dismiss",**args),r)
        r=await self.call("dialog_contact_bar_dismiss",target="human",operation_id="dismiss-noop")
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),1)
        self.assertIsInstance(writes[0],functions.messages.HidePeerSettingsBarRequest)

    async def test_protected_private_download_never_reads_attachment_bytes(self):
        from test_media import document
        state,calls,writes=self.fixture()
        message=ctx.native_message(ctx.HUMAN,mid=9)
        message.media=document()
        self.client.get_messages.return_value=message
        for method in ("download_media","download_artifact"):
            r=await self.call(method,target="human",message_id=9)
            self.assertEqual(r["error"]["kind"],"provider_content_protected",r)
            self.assertEqual(r["error"]["basis"],"native_private_dialog_flag")
        self.client.download_media.assert_not_awaited()
        self.assertFalse(writes)

    async def test_protected_message_and_fresh_group_flag(self):
        from test_media import document
        state,calls,writes=self.fixture()
        message=ctx.native_message(ctx.GROUP,mid=9)
        message.media=document()
        self.client.get_messages.return_value=message
        await self.call("identity",target="group")
        # The binding was resolved before the group became protected.
        actual=copy.deepcopy(ctx.GROUP)
        actual.noforwards=True
        previous=self.client.get_entity.side_effect
        self.client.get_entity.side_effect=lambda mid:actual if mid==GID else previous(mid)
        r=await self.call("download_artifact",target="group",message_id=9)
        self.assertEqual(r["error"]["kind"],"provider_content_protected",r)
        self.assertEqual(r["error"]["basis"],"native_chat_flag")
        message.noforwards=True
        r=await self.call("download_media",target="group",message_id=9)
        self.assertEqual(r["error"]["basis"],"native_message_flag")
        self.client.download_media.assert_not_awaited()
        self.assertFalse(writes)

    async def test_new_invalidations_do_not_leak_native_selections(self):
        state,calls,writes=self.fixture()
        updates=[types.UpdatePeerSettings(types.PeerUser(MID),state["settings"]),
                 types.UpdatePaidReactionPrivacy(state["paid"]),types.UpdateContactsReset()]
        rows=[list(normalize(u,ACTOR))[0] for u in updates]
        self.assertEqual([p for p,_ in rows],[MID,None,None])
        self.assertEqual([r["kind"] for _,r in rows],
                         ["peer_settings_changed","account_paid_reaction_privacy_changed","account_contacts_changed"])
        self.assertTrue(all(r["readback_required"] for _,r in rows))
        self.assertNotIn("private-link-fixture",str(rows))
        self.assertNotIn("access_hash",str(rows))
        self.assertNotIn("marked_id",rows[1][1])

    async def test_composed_private_dialog_scenario(self):
        state,calls,writes=self.fixture()
        scope={**ACCOUNT,"target":"human"}
        plan={"run_id":"privacy-scenario","steps":[
            {"id":"change","action":"dialog_private_configure","scope":scope,
             "args":{"field":"translations_disabled","value":True}},
            {"id":"read","action":"dialog_peer_settings_read","scope":scope,"args":{}},
            {"id":"verify","action":"assert","args":{"actual":{"$ref":"read","path":["result","privacy","translations_disabled"]},"equals":True}},
            {"id":"restore","action":"dialog_private_configure","scope":scope,
             "args":{"field":"translations_disabled","value":False}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertFalse(state["translations"])
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(len(writes),2)
