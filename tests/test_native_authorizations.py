# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exact native authorization management through the installed Core contract."""
import copy
import unittest
from datetime import datetime,timezone
from types import SimpleNamespace

from telethon import errors,functions,types

from telyx.config import AccountAccess
from telyx.core import Core
from test_peer_contexts import ContextTests,NativeContextSession,HUMAN

ACCOUNT={"network":"main","account":"alice"}
NOW=datetime(2026,12,3,tzinfo=timezone.utc)
SESSION_HASH=9223372036854775700
WEB_HASH=-9223372036854775700
PASSKEY_ID="fixture-private-passkey-selector"
BOT=202
OTHER_BOT=505


class NativeAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    def fixture(self,mode="normal"):
        self.grant()
        self.client.session.auth_key=SimpleNamespace(key_id=123456789)
        def device(hash_,current=False,unconfirmed=False):
            return types.Authorization(hash_,"Fixture device","Linux","13",111,"Fixture","1",
                NOW,NOW,"192.0.2.251","Private country","Private region",
                current=current,unconfirmed=unconfirmed,encrypted_requests_disabled=True)
        sessions={0:device(0,True),SESSION_HASH:device(SESSION_HASH,unconfirmed=True),-43:device(-43)}
        web={WEB_HASH:types.WebAuthorization(WEB_HASH,BOT,"fixture.example","Fixture browser","Linux",NOW,NOW,
                            "192.0.2.252","Private region"),
             44:types.WebAuthorization(44,OTHER_BOT,"other.example","Other browser","Linux",NOW,NOW,
                            "192.0.2.253","Private region")}
        passkeys={PASSKEY_ID:types.Passkey(PASSKEY_ID,"Fixture key",NOW,last_usage_date=NOW),
                  "another-key":types.Passkey("another-key","Another key",NOW)}
        writes=[]
        calls=[]
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.account.GetAuthorizationsRequest):
                if writes and mode=="lost_readback":
                    raise ConnectionError()
                rows=list(sessions.values())
                if mode=="duplicate":
                    rows=rows+[rows[0]]
                if mode=="missing_current":
                    rows=rows[1:]
                return types.account.Authorizations(180,copy.deepcopy(rows))
            if isinstance(req,functions.account.GetWebAuthorizationsRequest):
                if writes and mode=="lost_readback":
                    raise ConnectionError()
                return types.account.WebAuthorizations(copy.deepcopy(list(web.values())),[])
            if isinstance(req,functions.account.GetPasskeysRequest):
                return types.account.Passkeys(copy.deepcopy(list(passkeys.values())))
            if isinstance(req,functions.account.GetPasswordRequest):
                return types.account.Password(types.PasswordKdfAlgoUnknown(),types.SecurePasswordKdfAlgoUnknown(),
                    b"fixture-secret-random",has_password=True,has_recovery=True,
                    current_algo=types.PasswordKdfAlgoUnknown(),srp_B=b"fixture-srp-material",srp_id=123,
                    hint="fixture-secret-hint",email_unconfirmed_pattern="private-email",
                    login_email_pattern="private-login-email",pending_reset_date=NOW)
            writes.append(req)
            if mode=="rejected":
                raise errors.FreshResetAuthorisationForbiddenError(None)
            if mode=="unchanged":
                return True
            if mode=="negative_ack":
                return False
            if isinstance(req,functions.account.ChangeAuthorizationSettingsRequest):
                item=sessions[req.hash]
                if req.confirmed:
                    item.unconfirmed=False
                for field in ("encrypted_requests_disabled","call_requests_disabled"):
                    if getattr(req,field) is not None:
                        setattr(item,field,getattr(req,field))
            elif isinstance(req,functions.account.ResetAuthorizationRequest):
                del sessions[req.hash]
            elif isinstance(req,functions.account.ResetWebAuthorizationRequest):
                del web[req.hash]
            elif isinstance(req,functions.account.DeletePasskeyRequest):
                del passkeys[req.id]
            else:
                raise AssertionError(type(req))
            if mode=="lost":
                raise ConnectionError()
            return True
        self.client.side_effect=native
        return sessions,web,passkeys,writes,calls

    async def inventory(self,kind):
        r=await self.call("account_authorizations_list",kind=kind)
        self.assertTrue(r["ok"],r)
        return r["result"]["authorizations"]

    async def test_inventory_and_security_do_not_return_native_selectors_or_secrets(self):
        self.fixture()
        session=await self.inventory("session")
        web=await self.inventory("web")
        keys=await self.inventory("passkey")
        r=await self.call("account_security_read")
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["has_password"])
        self.assertTrue(r["result"]["has_recovery"])
        self.assertTrue(r["result"]["login_email_configured"])
        self.assertTrue(r["result"]["recovery_email_confirmation_pending"])
        self.assertEqual(r["result"]["pending_reset_date"],NOW.isoformat())
        combined=str([session,web,keys,r])
        for secret in (str(SESSION_HASH),str(WEB_HASH),PASSKEY_ID,"192.0.2.","Private region",
                       "private-email","private-login-email","fixture-secret","fixture-srp-material"):
            self.assertNotIn(secret,combined)
        self.assertEqual(len({row["authorization_ref"] for row in session+web+keys}),7)
        self.assertEqual(sum(row["current"] for row in session),1)
        self.assertEqual([row["marked_id"] for row in web],[BOT,OTHER_BOT])

    async def test_exact_session_patch_confirm_omission_and_replay(self):
        sessions,_,_,writes,_=self.fixture()
        ref=next(row["authorization_ref"] for row in await self.inventory("session") if row["unconfirmed"])
        args={"operation_id":"session-patch","authorization_ref":ref,"confirmed":True,"call_requests_disabled":True}
        r=await self.call("account_authorization_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertFalse(r["result"]["authorization"]["unconfirmed"])
        self.assertTrue(r["result"]["authorization"]["call_requests_disabled"])
        self.assertTrue(r["result"]["authorization"]["encrypted_requests_disabled"])
        self.assertEqual(writes[0].hash,SESSION_HASH)
        self.assertIsNone(writes[0].encrypted_requests_disabled)
        self.assertEqual(await self.call("account_authorization_set",**args),r)
        r=await self.call("account_authorization_set",**{**args,"operation_id":"no-op"})
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),1)
        self.assertIsNone(sessions[-43].call_requests_disabled)

    async def test_exact_other_session_web_and_passkey_revoke(self):
        sessions,web,keys,writes,_=self.fixture()
        for kind,predicate in (("session",lambda row:row["unconfirmed"]),
                               ("web",lambda row:row["marked_id"]==BOT),
                               ("passkey",lambda row:row["name"]=="Fixture key")):
            ref=next(row["authorization_ref"] for row in await self.inventory(kind) if predicate(row))
            args={"operation_id":"revoke-"+kind,"kind":kind,"authorization_ref":ref}
            r=await self.call("account_authorization_revoke",**args)
            self.assertTrue(r["ok"],r)
            self.assertTrue(r["result"]["revoked"])
            self.assertEqual(await self.call("account_authorization_revoke",**args),r)
            self.assertNotIn(ref,[row["authorization_ref"] for row in await self.inventory(kind)])
            r=await self.call("account_authorization_revoke",**{**args,"operation_id":"new-"+kind})
            self.assertEqual(r["error"]["kind"],"authorization_reference_not_found")
        self.assertEqual(set(sessions),{0,-43})
        self.assertEqual(set(web),{44})
        self.assertEqual(set(keys),{"another-key"})
        self.assertEqual(len(writes),3)

    async def test_current_session_requires_own_logout_lifecycle_and_invalid_ref(self):
        _,_,_,writes,_=self.fixture()
        ref=next(row["authorization_ref"] for row in await self.inventory("session") if row["current"])
        r=await self.call("account_authorization_revoke",operation_id="self",kind="session",authorization_ref=ref)
        self.assertEqual(r["error"]["kind"],"current_session_logout_requires_lifecycle")
        r=await self.call("account_authorization_revoke",operation_id="wrong-kind",kind="passkey",authorization_ref=ref)
        self.assertEqual(r["error"]["kind"],"authorization_reference_not_found")
        self.assertEqual(writes,[])

    async def test_unknown_effect_and_native_rejection_durable(self):
        for mode in ("lost","lost_readback","unchanged","negative_ack","rejected"):
            sessions,_,_,writes,_=self.fixture(mode)
            ref=next(row["authorization_ref"] for row in await self.inventory("session") if row["unconfirmed"])
            args={"operation_id":mode,"kind":"session","authorization_ref":ref}
            r=await self.call("account_authorization_revoke",**args)
            self.assertEqual(r["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown",r)
            self.assertEqual(r["progress"]["authorization_ref"],ref)
            self.assertEqual(await self.call("account_authorization_revoke",**args),r)
            self.assertEqual(len(writes),1)
        await self.core.close()
        self.core=Core(self.state,adapter=NativeContextSession)
        self.client=self.core.sessions["alice"].fake
        self.grant()
        r=await self.call("account_operation",operation_id="lost")
        self.assertEqual(r["outcome"],"outcome_unknown")
        self.client.assert_not_awaited()

    async def test_web_scope_live_and_historical_recovery(self):
        _,web,_,writes,_=self.fixture()
        rows=await self.inventory("web")
        allowed,denied=[row["authorization_ref"] for row in rows]
        self.grant("custom_access",methods=["account_authorizations_list","account_authorization_revoke",
                   "account_operation","account_operation_list"],peer_ids=[BOT])
        r=await self.call("account_authorizations_list",kind="web")
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["peer_selection_partial"])
        self.assertEqual([row["authorization_ref"] for row in r["result"]["authorizations"]],[allowed])
        r=await self.call("account_authorization_revoke",operation_id="outside",kind="web",authorization_ref=denied)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        r=await self.call("account_authorization_revoke",operation_id="inside",kind="web",authorization_ref=allowed)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["affected_peer_ids"],[BOT])
        self.grant("custom_access",methods=["account_operation","account_operation_list"],peer_ids=[OTHER_BOT])
        r=await self.call("account_operation",operation_id="inside")
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        r=await self.call("account_operation_list")
        self.assertTrue(r["ok"],r)
        self.assertNotIn("inside",str(r["result"]["operations"]))
        self.assertEqual(set(web),{44})

    async def test_invalid_snapshot_read_only_and_scenario_reference(self):
        for mode in ("duplicate","missing_current"):
            _,_,_,writes,_=self.fixture(mode)
            r=await self.call("account_authorizations_list",kind="session")
            self.assertFalse(r["ok"],r)
            self.assertEqual(writes,[])
        _,_,_,writes,_=self.fixture()
        ref=(await self.inventory("session"))[1]["authorization_ref"]
        self.grant("read_only")
        r=await self.call("account_authorization_set",operation_id="read-only",authorization_ref=ref,confirmed=True)
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.grant()
        plan={"run_id":"native-session","steps":[
            {"id":"inventory","action":"account_authorizations_list","scope":ACCOUNT,"args":{"kind":"session"}},
            {"id":"patch","action":"account_authorization_set","scope":ACCOUNT,
             "args":{"authorization_ref":{"$ref":"inventory","path":["result","authorizations",1,"authorization_ref"]},
                     "call_requests_disabled":True}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"patch","path":["result","authorization","call_requests_disabled"]},
                                                    "equals":True}}]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),r)
        self.assertEqual(len(writes),1)


del ContextTests
