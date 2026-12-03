# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest

from telethon import functions,types,errors
from telyx.config import AccountAccess
from telyx.native_participants import banned_fields
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,SUPERGROUP,GROUP
from test_chat_management import channel_full,basic_full,PHOTO


class ChatSettingsTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def fixture(self,mode="normal",basic=False):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        base=GROUP if basic else SUPERGROUP
        flags={"noforwards":False,"default_banned_rights":types.ChatBannedRights(None,send_photos=True)}
        if not basic:
            flags.update(username="fixture_group",join_to_send=False,join_request=False,
                         forum=False,forum_tabs=False,signatures=False,signature_profiles=False)
        full={"ttl_period":0}
        if not basic:
            full.update(hidden_prehistory=False,participants_hidden=False,slowmode_seconds=0)
        calls=[]
        async def native(req):
            calls.append(req)
            if isinstance(req,(functions.messages.GetFullChatRequest,functions.channels.GetFullChannelRequest)):
                if mode=="lost_readback" and len(calls)>2:
                    raise ConnectionError()
                if basic:
                    entity=types.Chat(base.id,base.title,PHOTO,2,None,1,**flags)
                    response=basic_full(entity,"Fixture",[types.ChatParticipantCreator(101)])
                else:
                    entity=types.Channel(base.id,base.title,PHOTO,None,megagroup=True,access_hash=base.access_hash,**flags)
                    response=channel_full(entity,"Fixture")
                for k,v in full.items():
                    setattr(response.full_chat,k,v)
                return response
            for key in ("channel","peer"):
                if hasattr(req,key):
                    self.assertEqual(peer_id(getattr(req,key)),peer_id(base))
            if mode=="rejected":
                raise errors.ChatAdminRequiredError(None)
            if mode=="mismatch":
                return True
            if isinstance(req,functions.channels.UpdateUsernameRequest):
                flags["username"]=req.username or None
            elif isinstance(req,functions.messages.ToggleNoForwardsRequest):
                flags["noforwards"]=req.enabled
            elif isinstance(req,functions.channels.ToggleJoinToSendRequest):
                flags["join_to_send"]=req.enabled
            elif isinstance(req,functions.channels.ToggleJoinRequestRequest):
                flags["join_request"]=req.enabled
            elif isinstance(req,functions.channels.TogglePreHistoryHiddenRequest):
                full["hidden_prehistory"]=req.enabled
            elif isinstance(req,functions.channels.ToggleParticipantsHiddenRequest):
                full["participants_hidden"]=req.enabled
            elif isinstance(req,functions.channels.ToggleSlowModeRequest):
                full["slowmode_seconds"]=req.seconds
            elif isinstance(req,functions.messages.SetHistoryTTLRequest):
                full["ttl_period"]=req.period
            elif isinstance(req,functions.channels.ToggleSignaturesRequest):
                flags.update(signatures=req.signatures_enabled,signature_profiles=req.profiles_enabled)
            elif isinstance(req,functions.channels.ToggleForumRequest):
                flags.update(forum=req.enabled,forum_tabs=req.tabs)
            elif isinstance(req,functions.messages.EditChatDefaultBannedRightsRequest):
                flags["default_banned_rights"]=req.banned_rights
            else:
                raise AssertionError(type(req))
            # Check native TL encoding as well as modeled provider readback.
            bytes(req)
            if mode=="not_modified":
                raise errors.ChatNotModifiedError(None)
            return True
        self.client.side_effect=native
        return flags,full,calls

    async def test_native_settings_exact_replay_and_patch_preservation(self):
        flags,full,calls=self.fixture()
        settings=[
            ("username","new_fixture"),("no_forwards",True),("join_to_send",True),
            ("join_request",True),("hidden_prehistory",True),("participants_hidden",True),
            ("slowmode_seconds",30),("ttl_period",86400),
            ("signatures",{"profiles":True}),("forum",{"enabled":True}),
            ("forum",{"tabs":True}),("default_restrictions",{"send_polls":True}),
            ("default_restrictions",{"send_photos":False}),("forum",{"enabled":False}),
            ("signatures",{"enabled":False}),("username",""),
        ]
        for index,(field,value) in enumerate(settings):
            args={"operation_id":f"setting-{index}","field":field,"value":value}
            result=await self.call("supergroup","chat_configure",**args)
            self.assertTrue(result["ok"],result)
            self.assertEqual(await self.call("supergroup","chat_configure",**args),result)
        self.assertTrue(flags["default_banned_rights"].send_polls)
        self.assertFalse(flags["default_banned_rights"].send_photos)
        self.assertFalse(flags["forum"])
        self.assertFalse(flags["forum_tabs"])
        self.assertFalse(flags["signatures"])
        self.assertFalse(flags["signature_profiles"])
        self.assertIsNone(flags["username"])
        self.assertEqual(full["slowmode_seconds"],30)
        self.assertEqual(full["ttl_period"],86400)
        self.assertEqual(sum(not isinstance(x,functions.channels.GetFullChannelRequest) for x in calls),len(settings))

    async def test_basic_chat_supported_settings_and_native_peer_shape(self):
        _,_,calls=self.fixture(basic=True)
        for field,value in (("no_forwards",True),("ttl_period",86400),("default_restrictions",{"send_polls":True})):
            result=await self.call("group","chat_configure",operation_id=field,field=field,value=value)
            self.assertTrue(result["ok"],result)
        self.assertTrue(any(isinstance(c,functions.messages.EditChatDefaultBannedRightsRequest) for c in calls))

    async def test_definitive_provider_rejection_unknown_and_not_modified_readback(self):
        for mode in ("rejected","mismatch","lost_readback","not_modified"):
            _,_,calls=self.fixture(mode)
            args={"operation_id":mode,"field":"no_forwards","value":True}
            r=await self.call("supergroup","chat_configure",**args)
            self.assertEqual(r["outcome"],"provider_rejected" if mode=="rejected" else
                             "confirmed" if mode=="not_modified" else "outcome_unknown",r)
            self.assertEqual(await self.call("supergroup","chat_configure",**args),r)
            self.assertEqual(sum(isinstance(c,functions.messages.ToggleNoForwardsRequest) for c in calls),1)

    async def test_validation_and_read_only_without_provider_effect(self):
        _,_,calls=self.fixture()
        for field,value in (("slowmode_seconds",True),("ttl_period",-1),("forum",{"unsupported":True}),("no_forwards","yes")):
            r=await self.call("supergroup","chat_configure",operation_id=field,field=field,value=value)
            self.assertEqual(r["error"]["kind"],"invalid_request")
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        r=await self.call("supergroup","chat_configure",operation_id="denied",field="forum",value={"enabled":True})
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.assertEqual(calls,[])


del ContextTests
