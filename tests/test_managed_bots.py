# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

from types import SimpleNamespace

from telethon import functions, types

from telyx.bot_api import read_token
from telyx.config import AccountAccess, TelyxError
from telyx.store import encode
from fixture_lifecycle import LifecycleFixture, synthetic_token


class ManagedNative:
    def __init__(self, provider, manager_id):
        self.provider=provider
        self.manager_id=manager_id
        self.relationship=manager_id
        self.creates=0
        self.lost=False
        self.enabled=True

    def entity(self,username,mid):
        return types.User(id=mid,username=username,first_name="Fixture",bot=True,
                          access_hash=17,bot_can_manage_bots=self.enabled if mid==self.manager_id else False)

    async def get_entity(self,mid):
        return next(self.entity(name,value) for name,value in self.provider.bots.items() if value==mid)

    async def __call__(self,request):
        if isinstance(request,functions.bots.CheckUsernameRequest):
            return request.username not in self.provider.bots
        if isinstance(request,functions.bots.CreateBotRequest):
            assert request.manager_id.user_id==self.manager_id
            self.creates+=1
            self.provider.add(request.username)
            if self.lost:
                raise TimeoutError()
            return self.entity(request.username,self.provider.bots[request.username])
        if isinstance(request,functions.bots.GetAdminedBotsRequest):
            return [self.entity(name,mid) for name,mid in self.provider.bots.items()]
        if isinstance(request,functions.users.GetFullUserRequest):
            return SimpleNamespace(full_user=SimpleNamespace(id=request.id.user_id,
                                                            bot_manager_id=self.relationship))
        raise AssertionError(type(request))


class ManagedBotTests(LifecycleFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.manager_token=self.token("other_bot","other.token")
        self.manager_id=self.provider.bots["other_bot"]
        self.native=ManagedNative(self.provider,self.manager_id)
        self.core.sessions["alice"].client=self.native
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        self.get_tokens=0
        self.rotate_calls=0
        self.rotation_lost=False
        self.token_failure=False
        original=self.provider.api
        def make_api(token,network,timeout):
            fallback=original(token,network,timeout)
            async def call(method,**params):
                if method=="getManagedBotToken":
                    assert token==self.manager_token
                    self.get_tokens+=1
                    if self.token_failure:
                        raise TelyxError("provider_rejected",provider_code=503)
                    return next(t for t,name in self.provider.tokens.items()
                                if self.provider.bots[name]==params["user_id"])
                if method=="replaceManagedBotToken":
                    self.assertEqual(token,self.manager_token)
                    self.rotate_calls+=1
                    old=next(t for t,name in self.provider.tokens.items() if self.provider.bots[name]==params["user_id"])
                    name=self.provider.tokens.pop(old)
                    new=synthetic_token(params["user_id"],"z")
                    self.provider.tokens[new]=name
                    if self.rotation_lost:
                        raise TimeoutError()
                    return new
                return await fallback.call(method,**params)
            return SimpleNamespace(call=call)
        self.core.lifecycle.api=make_api
        self.args={"username":"synthetic_bot","name":"Managed fixture","manager_target":"other"}

    async def test_create_verify_private_token_and_replay(self):
        result=await self.call("bot_create","managed",**self.args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["manager_bot_id"],self.manager_id)
        self.assertEqual(result["result"]["creation_flow"],"managed_bot")
        self.assertEqual(await self.call("bot_create","managed",**self.args),result)
        self.assertEqual(self.native.creates,1)
        self.assertEqual(self.get_tokens,1)
        token=read_token(self.state/"probe.token")
        self.assertEqual((self.state/"probe.token").stat().st_mode & 0o777,0o600)
        self.assertNotIn(token,encode(result))
        self.assertNotIn(token,encode(self.core.journal.db.execute("SELECT response,intent FROM operations").fetchall()))

    async def test_lost_create_response_reconciles_without_resubmission(self):
        self.native.lost=True
        result=await self.call("bot_create","lost",**self.args)
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertEqual(result["progress"]["stage"],"managed_create_intent")
        blocked=await self.call("bot_create","duplicate",**self.args)
        self.assertEqual(blocked["error"]["kind"],"creation_requires_reconciliation",blocked)
        self.native.relationship=self.manager_id+99
        denied=await self.call("target_reconcile","lost")
        self.assertEqual(denied["error"]["kind"],"managed_bot_relationship_unconfirmed",denied)
        self.assertEqual(self.get_tokens,0)
        self.native.relationship=self.manager_id
        recovered=await self.call("target_reconcile","lost")
        self.assertTrue(recovered["ok"],recovered)
        self.assertEqual(self.native.creates,1)
        self.assertEqual(self.get_tokens,1)
        self.assertEqual(recovered["result"]["original_outcome"],"outcome_unknown")
        self.assertTrue((self.state/"probe.token").exists())

    async def test_token_failure_and_permission_recovery(self):
        self.native.enabled=False
        denied=await self.call("bot_create","disabled",**self.args)
        self.assertEqual(denied["error"]["kind"],"managed_bot_manager_permission_missing")
        self.assertEqual(self.native.creates,0)
        self.native.enabled=True
        self.token_failure=True
        result=await self.call("bot_create","tokenlost",**self.args)
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertEqual(result["progress"]["stage"],"managed_bot_created")
        self.token_failure=False
        recovered=await self.call("target_reconcile","tokenlost")
        self.assertTrue(recovered["ok"],recovered)
        self.assertEqual(self.native.creates,1)
        self.assertEqual(self.get_tokens,2)

    async def test_manager_peer_grant_is_required(self):
        await self.core.sessions["alice"].identity("other")
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["bot_create"],peer_ids=[999])
        denied=await self.call("bot_create","denied",**self.args)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(self.native.creates,0)

    async def test_managed_rotation_private_same_identity_replay(self):
        created=await self.call("bot_create","create",**self.args)
        self.assertTrue(created["ok"],created)
        old=read_token(self.state/"probe.token")
        result=await self.call("bot_rotate","rotate",manager_target="other")
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["rotation_flow"],"managed_bot")
        self.assertEqual(result["result"]["bot_id"],created["result"]["bot_id"])
        self.assertNotIn(old,self.provider.tokens)
        new=read_token(self.state/"probe.token")
        self.assertNotEqual(new,old)
        self.assertEqual(await self.call("bot_rotate","rotate",manager_target="other"),result)
        self.assertEqual(self.rotate_calls,1)
        history=encode(self.core.journal.db.execute("SELECT response,intent FROM operations").fetchall())
        self.assertNotIn(old,history)
        self.assertNotIn(new,history)

    async def test_managed_rotation_lost_response_reconciles_without_replacing_again(self):
        self.assertTrue((await self.call("bot_create","create",**self.args))["ok"])
        old=read_token(self.state/"probe.token")
        self.rotation_lost=True
        result=await self.call("bot_rotate","lost-rotation",manager_target="other")
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertEqual(result["progress"]["stage"],"managed_rotate_intent")
        self.assertEqual(read_token(self.state/"probe.token"),old)
        self.native.relationship=self.manager_id+1
        denied=await self.call("target_reconcile","lost-rotation")
        self.assertEqual(denied["error"]["kind"],"managed_bot_relationship_unconfirmed",denied)
        self.native.relationship=self.manager_id
        recovered=await self.call("target_reconcile","lost-rotation")
        self.assertTrue(recovered["ok"],recovered)
        self.assertEqual(recovered["result"]["original_outcome"],"outcome_unknown")
        self.assertNotEqual(read_token(self.state/"probe.token"),old)
        self.assertEqual(self.rotate_calls,1)

del LifecycleFixture
