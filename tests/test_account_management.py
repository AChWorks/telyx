# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Actual Core, journal, authority and native TL account-management boundary."""
import asyncio
import json
import unittest

from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.core import Core
from telyx.models import InviteInspect
from telyx.peers import peer_id
from test_peer_contexts import ContextTests, NativeContextSession, HUMAN, CHANNEL, OTHER_CHANNEL, native_message


ACCOUNT = {"network":"main","account":"alice"}
INVITE = "synthetic-private-invite"
OTHER = "another-fixture-invite"


class AccountManagementTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = ContextTests.asyncSetUp
    asyncTearDown = ContextTests.asyncTearDown

    def grant(self, mode="full_management", **fields):
        self.core.accounts["alice"].ai_access = AccountAccess(mode=mode, **fields)

    async def call(self, method, **args):
        return await self.core.dispatch(method, {**ACCOUNT, **args})

    def profile_fixture(self, *, fail=None):
        values = {"first_name":"Original", "last_name":"Last", "about":"Original bio"}
        calls = []
        def user():
            return types.User(101,is_self=True,first_name=values["first_name"],
                              last_name=values["last_name"],premium=True,phone="synthetic-phone",access_hash=18)
        async def native(req):
            calls.append(type(req))
            if isinstance(req, functions.users.GetFullUserRequest):
                self.assertIsInstance(req.id,types.InputUserSelf)
                if fail == "readback" and values["first_name"] == "Changed":
                    raise ConnectionError()
                full = types.UserFull(101,types.PeerSettings(),types.PeerNotifySettings(),0,about=values["about"])
                return types.users.UserFull(full,[],[user()])
            if isinstance(req, functions.account.UpdateProfileRequest):
                if fail == "rejected":
                    raise errors.FirstNameInvalidError(None)
                for key in values:
                    if getattr(req,key) is not None:
                        values[key] = getattr(req,key)
                if fail == "lost":
                    raise ConnectionError()
                if fail == "foreign":
                    return types.User(404)
                return user()
            raise AssertionError(type(req))
        self.client.side_effect = native
        return values,calls

    def invite_fixture(self, *, mode="normal", already=False, known=False):
        state = {"joined":already}
        calls = []
        async def native(req):
            calls.append(type(req))
            self.assertIn(req.hash, (INVITE,OTHER))
            if isinstance(req,functions.messages.CheckChatInviteRequest):
                if mode == "expired":
                    raise errors.InviteHashExpiredError(None)
                if state["joined"]:
                    if mode == "readback":
                        raise ConnectionError()
                    return types.ChatInviteAlready(OTHER_CHANNEL if mode=="mismatch" else CHANNEL)
                if known:
                    return types.ChatInvitePeek(CHANNEL,None)
                return types.ChatInvite("Synthetic",types.PhotoEmpty(1),2,0,
                     channel=True,megagroup=True,request_needed=mode=="pending",
                     subscription_pricing=types.StarsSubscriptionPricing(30,1) if mode=="paid" else None)
            if isinstance(req,functions.messages.ImportChatInviteRequest):
                if mode == "pending":
                    raise errors.InviteRequestSentError(None)
                if mode == "rejected":
                    raise errors.InviteHashInvalidError(None)
                state["joined"] = True
                if mode == "lost":
                    raise ConnectionError()
                return types.Updates([],[],[OTHER_CHANNEL],None,1)
            raise AssertionError(type(req))
        self.client.side_effect = native
        return state,calls

    async def test_profile_read_update_exact_replay_and_restore(self):
        values,calls = self.profile_fixture()
        self.grant("read_only")
        result = await self.call("account_profile")
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["premium"])
        self.assertNotIn("synthetic-phone",json.dumps(result))
        self.assertNotIn("access_hash",json.dumps(result))
        denied = await self.call("account_profile_update",operation_id="profile",first_name="Changed")
        self.assertEqual(denied["error"]["kind"],"authority_method_denied")
        self.grant()
        args = {"operation_id":"profile","first_name":"Changed","about":""}
        result = await self.call("account_profile_update",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(values,{"first_name":"Changed","last_name":"Last","about":""})
        self.assertEqual(result["identity"]["target"],None)
        self.assertEqual(result["intent"]["fields"],["about","first_name"])
        self.assertEqual(await self.call("account_profile_update",**args),result)
        self.assertEqual(calls.count(functions.account.UpdateProfileRequest),1)
        self.assertEqual(await self.call("account_operation",operation_id="profile"),result)
        conflict = await self.call("account_profile_update",operation_id="profile",first_name="Different")
        self.assertEqual(conflict["error"]["kind"],"operation_identity_conflict")
        self.assertEqual((await self.call("account_operation_list"))["result"]["operations"][0]["operation_id"],"profile")
        restore = await self.call("account_profile_update",operation_id="restore",first_name="Original",about="Original bio")
        self.assertTrue(restore["ok"],restore)
        self.assertEqual(values["first_name"],"Original")

    async def test_profile_rejection_unknown_and_no_false_success(self):
        self.grant()
        for mode in ("rejected","lost","readback","foreign"):
            values,calls = self.profile_fixture(fail=mode)
            result = await self.call("account_profile_update",operation_id=mode,first_name="Changed")
            self.assertEqual(result["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown",result)
            self.assertEqual(await self.call("account_profile_update",operation_id=mode,first_name="Changed"),result)
            self.assertEqual(calls.count(functions.account.UpdateProfileRequest),1)

    async def test_contacts_and_read_only_unregistered_history(self):
        other = types.User(505,first_name="Another fixture",phone="private-fixture",access_hash=19)
        self.grant("custom_access",methods=["contacts_list","peer_history"],peer_ids=[other.id])
        self.client.return_value=types.contacts.Contacts([types.Contact(HUMAN.id,True),types.Contact(other.id,False)],2,[HUMAN,other])
        result = await self.call("contacts_list")
        self.assertEqual([p["marked_id"] for p in result["result"]["peers"]],[other.id],result)
        self.assertNotIn("private-fixture",json.dumps(result))
        self.client.return_value=types.contacts.ContactsNotModified()
        self.assertEqual((await self.call("contacts_list"))["error"]["kind"],"contacts_snapshot_unavailable")
        self.client.get_entity.side_effect=None
        self.client.get_entity.return_value=other
        self.client.get_messages.return_value=[native_message(other,outgoing=False)]
        before=(self.state/"config.json").read_bytes()
        result=await self.call("peer_history",marked_id=other.id)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["messages"][0]["peer_id"],other.id)
        self.assertEqual((self.state/"config.json").read_bytes(),before)
        self.assertEqual(self.core.journal.db.execute("SELECT count(*) FROM events").fetchone()[0],0)
        self.client.get_entity.reset_mock()
        denied=await self.call("peer_history",marked_id=HUMAN.id)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.client.get_entity.assert_not_awaited()
        self.grant("read_only")
        self.client.get_entity.return_value=HUMAN
        self.assertEqual((await self.call("peer_history",marked_id=other.id))["error"]["kind"],"peer_identity_mismatch")

    async def test_contact_add_rename_remove_and_scope(self):
        actual={"names":None}
        calls=[]
        async def native(req):
            calls.append(type(req))
            if isinstance(req,functions.contacts.GetContactsRequest):
                if actual["names"] is None:
                    return types.contacts.Contacts([],0,[])
                name,last=actual["names"]
                user=types.User(HUMAN.id,first_name=name,last_name=last,phone="private-phone",access_hash=81)
                return types.contacts.Contacts([types.Contact(HUMAN.id,False)],1,[user])
            if isinstance(req,functions.contacts.AddContactRequest):
                self.assertEqual(peer_id(req.id),HUMAN.id)
                self.assertEqual(req.phone,"")
                self.assertFalse(req.add_phone_privacy_exception)
                actual["names"]=(req.first_name,req.last_name)
                return types.Updates([],[],[],None,1)
            if isinstance(req,functions.contacts.DeleteContactsRequest):
                self.assertEqual([peer_id(user) for user in req.id],[HUMAN.id])
                actual["names"]=None
                return types.Updates([],[],[],None,1)
            raise AssertionError(type(req))
        self.client.side_effect=native
        self.grant("custom_access",methods=["contact_add"],peer_ids=[peer_id(CHANNEL)])
        denied=await self.call("contact_add",operation_id="denied",marked_id=HUMAN.id,first_name="New")
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.client.get_entity.assert_not_awaited()
        self.grant()
        args={"operation_id":"contact","marked_id":HUMAN.id,"first_name":"New"}
        result=await self.call("contact_add",**args)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["is_contact"])
        self.assertNotIn("private-phone",json.dumps(result))
        self.assertEqual(await self.call("contact_add",**args),result)
        result=await self.call("contact_add",operation_id="rename",marked_id=HUMAN.id,
                               first_name="Changed",last_name="Last")
        self.assertTrue(result["ok"],result)
        self.assertEqual(actual["names"],("Changed","Last"))
        result=await self.call("contact_remove",operation_id="remove",marked_id=HUMAN.id)
        self.assertTrue(result["ok"],result)
        self.assertFalse(result["result"]["is_contact"])
        self.assertIsNone(actual["names"])
        result=await self.call("contact_remove",operation_id="remove-again",marked_id=HUMAN.id)
        self.assertEqual(result["result"]["transition"],"already_in_requested_state")
        self.assertEqual(calls.count(functions.contacts.AddContactRequest),2)
        self.assertEqual(calls.count(functions.contacts.DeleteContactsRequest),1)
        self.grant("custom_access",methods=["account_operation","account_operation_list"],
                   peer_ids=[peer_id(CHANNEL)])
        self.assertEqual((await self.call("account_operation",operation_id="contact"))["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("account_operation_list"))["result"]["operations"],[])

    async def test_contact_incomplete_absence_not_confirmed(self):
        self.grant()
        calls=[]
        async def native(req):
            calls.append(type(req))
            if isinstance(req,functions.contacts.GetContactsRequest):
                return types.contacts.Contacts([types.Contact(HUMAN.id,False)],1,[])
            if isinstance(req,functions.contacts.DeleteContactsRequest):
                return types.Updates([],[],[],None,1)
            raise AssertionError(type(req))
        self.client.side_effect=native
        args={"operation_id":"missing-evidence","marked_id":HUMAN.id}
        result=await self.call("contact_remove",**args)
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertEqual(await self.call("contact_remove",**args),result)
        self.assertEqual(calls.count(functions.contacts.DeleteContactsRequest),1)

    async def test_revocation_before_invite_import_does_not_submit(self):
        self.grant()
        calls=[]
        async def native(req):
            calls.append(type(req))
            if isinstance(req,functions.messages.CheckChatInviteRequest):
                if len(calls)==2:
                    self.grant("read_only")
                return types.ChatInvite("Synthetic",types.PhotoEmpty(1),2,0)
            raise AssertionError(type(req))
        self.client.side_effect=native
        result=await self.call("invite_join",operation_id="revoked",invite_hash=INVITE)
        self.assertFalse(result["ok"],result)
        self.assertNotIn(functions.messages.ImportChatInviteRequest,calls)

    async def test_actual_terminal_private_invite_pending_and_recovery(self):
        from test_operator_credentials import CredentialTests
        from telyx.local_api import PrivateSocket, api_app
        from telyx.recovery import Recovery
        import uvicorn

        self.grant()
        _, calls = self.invite_fixture(mode="pending")
        listeners = []
        servers = []
        tasks = []
        try:
            for name, operator in (("api.sock", False), ("operator.sock", True)):
                listener = PrivateSocket(self.state / name)
                listeners.append(listener)
                server = uvicorn.Server(uvicorn.Config(
                    api_app(self.core, operator=operator), lifespan="off",
                    log_level="warning", access_log=False))
                servers.append(server)
                tasks.append(asyncio.create_task(server.serve(sockets=[listener.sock])))
            async with asyncio.timeout(10):
                while not all(server.started for server in servers):
                    self.assertFalse(any(task.done() for task in tasks))
                    await asyncio.sleep(.02)
            transcript = await asyncio.to_thread(
                CredentialTests.cli_pty, self, "interactive", [
                    (b"Peers & membership", b"10\n1\n5\n"),
                    (b"Private invitation link or hash (hidden) (Enter to cancel): ", INVITE.encode() + b"\n"),
                    (b"Join using this invitation", b"1\n"),
                    (b"Join request submitted. Membership is awaiting approval.", b"0\n0\n0\n"),
                ])
            self.assertNotIn(INVITE.encode(), transcript)
            self.assertIn(b"awaiting approval", transcript)
            self.assertEqual(calls.count(functions.messages.ImportChatInviteRequest), 1)
            records, invalid = Recovery(self.state).records("operation")
            self.assertEqual(invalid, 0)
            # If the operator acknowledged the completed request, its locator
            # can be removed; the account journal must always retain evidence.
            listed = await self.call("account_operation_list")
            self.assertTrue(listed["ok"], listed)
            operations = listed["result"]["operations"]
            self.assertEqual(len(operations), 1)
            op_id = operations[0]["operation_id"]
            result = await self.call("account_operation", operation_id=op_id)
            self.assertEqual(result["result"]["state"], "pending_approval")
            self.assertIsNone(result["identity"]["target"])
            self.assertNotIn(INVITE, json.dumps(result))
            for _, record in records:
                self.assertNotIn("target", record)
                self.assertEqual(record["operation_id"], op_id)
                self.assertNotIn(INVITE, json.dumps(record))
        finally:
            for server in servers:
                server.should_exit = True
            if tasks:
                await asyncio.wait_for(asyncio.gather(*tasks), 10)
            for listener in listeners:
                listener.close()

    async def test_invite_forms_exact_replay_and_no_secret_in_evidence(self):
        for form in (INVITE,"https://t.me/+"+INVITE,"t.me/joinchat/"+INVITE,"tg://join?invite="+INVITE):
            self.assertEqual(InviteInspect.model_validate({**ACCOUNT,"invite_hash":form}).invite_hash,INVITE)
        for bad in ("https://example.org/+"+INVITE,"https://t.me/some_username","tg://join?invite=x&invite=y"):
            self.assertEqual((await self.call("invite_inspect",invite_hash=bad))["error"]["kind"],"invalid_request")
        self.grant()
        state,calls=self.invite_fixture()
        preview=await self.call("invite_inspect",invite_hash=INVITE)
        self.assertEqual(preview["result"]["state"],"invite_info")
        self.assertEqual(calls.count(functions.messages.ImportChatInviteRequest),0)
        first=await self.call("invite_join",operation_id="join",invite_hash=INVITE)
        self.assertTrue(first["ok"],first)
        self.assertEqual(first["result"]["peer"]["marked_id"],peer_id(CHANNEL))
        self.assertTrue(first["result"]["is_member"])
        self.assertEqual(await self.call("invite_join",operation_id="join",invite_hash="https://t.me/+"+INVITE),first)
        second=await self.call("invite_join",operation_id="join-again",invite_hash=INVITE)
        self.assertEqual(second["result"]["transition"],"already_in_requested_state")
        self.assertEqual(calls.count(functions.messages.ImportChatInviteRequest),1)
        self.assertEqual((await self.call("invite_join",operation_id="join",invite_hash=OTHER))["error"]["kind"],"operation_identity_conflict")
        rows=self.core.journal.db.execute("SELECT * FROM operations").fetchall()
        self.assertNotIn(INVITE,json.dumps(rows))
        self.assertNotIn(INVITE,json.dumps(first))
        self.assertEqual(await self.call("account_operation",operation_id="join"),first)
        await self.core.close()
        self.core=Core(self.state,adapter=NativeContextSession)
        self.session=self.core.sessions["alice"]
        self.client=self.session.fake
        self.grant()
        self.assertEqual(await self.call("invite_join",operation_id="join",invite_hash=INVITE),first)
        self.client.assert_not_awaited()

    async def test_invite_pending_paid_expired_rejection_and_uncertainty(self):
        self.grant()
        for mode in ("pending","paid","expired","rejected","lost","readback","mismatch"):
            with self.subTest(mode=mode):
                state,calls=self.invite_fixture(mode=mode,known=mode=="mismatch")
                result=await self.call("invite_join",operation_id=mode,invite_hash=INVITE)
                if mode=="pending":
                    self.assertTrue(result["ok"],result)
                    self.assertEqual(result["result"]["state"],"pending_approval")
                    self.assertIsNone(result["result"]["is_member"])
                elif mode in ("paid","expired"):
                    self.assertFalse(result["ok"],result)
                    self.assertEqual(calls.count(functions.messages.ImportChatInviteRequest),0)
                    continue
                elif mode=="rejected":
                    self.assertEqual(result["outcome"],"provider_rejected",result)
                else:
                    self.assertEqual(result["outcome"],"outcome_unknown",result)
                self.assertEqual(await self.call("invite_join",operation_id=mode,invite_hash=INVITE),result)
                self.assertEqual(calls.count(functions.messages.ImportChatInviteRequest),1)

    async def test_invite_authority_and_concurrent_join(self):
        self.grant("custom_access",methods=["invite_inspect","invite_join","account_operation","account_operation_list"],
                   peer_ids=[peer_id(CHANNEL)])
        state,calls=self.invite_fixture()
        self.assertEqual((await self.call("invite_inspect",invite_hash=INVITE))["error"]["kind"],"authority_peer_unverified")
        self.assertEqual((await self.call("invite_join",operation_id="not-known",invite_hash=INVITE))["error"]["kind"],"authority_peer_unverified")
        self.assertNotIn(functions.messages.ImportChatInviteRequest,calls)
        self.grant()
        state,calls=self.invite_fixture()
        a,b=await asyncio.gather(self.call("invite_join",operation_id="a",invite_hash=INVITE),
                                 self.call("invite_join",operation_id="b",invite_hash=INVITE))
        self.assertTrue(a["ok"],a)
        self.assertTrue(b["ok"],b)
        self.assertEqual(calls.count(functions.messages.ImportChatInviteRequest),1)
        self.grant("custom_access",methods=["account_operation","account_operation_list"],peer_ids=[peer_id(OTHER_CHANNEL)])
        self.assertEqual((await self.call("account_operation",operation_id="a"))["error"]["kind"],"authority_peer_denied")
        self.assertEqual((await self.call("account_operation_list"))["result"]["operations"],[])
        self.grant("custom_access",methods=["account_operation","account_operation_list"],peer_ids=[peer_id(CHANNEL)])
        self.assertTrue((await self.call("account_operation",operation_id="a"))["ok"])
        self.assertEqual(len((await self.call("account_operation_list"))["result"]["operations"]),2)

    async def test_invite_scenario_and_restricted_historical_evidence(self):
        self.grant()
        self.invite_fixture(known=True)
        plan={"run_id":"private-join","steps":[
            {"id":"inspect","action":"invite_inspect","scope":ACCOUNT,"args":{"invite_hash":INVITE}},
            {"id":"join","action":"invite_join","scope":ACCOUNT,"args":{"invite_hash":INVITE}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"join","path":["result","is_member"]},"equals":True}},
            {"id":"associate","action":"peer_associate","scope":ACCOUNT,
             "args":{"marked_id":{"$ref":"join","path":["result","peer","marked_id"]}}}
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertNotIn(INVITE,json.dumps(result))
        self.assertEqual((await self.core.dispatch("scenario_run",plan)),result)
        self.grant("custom_access",methods=["scenario_status"],peer_ids=[peer_id(OTHER_CHANNEL)])
        denied=await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]})
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")

del ContextTests
