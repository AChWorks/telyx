# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exact invite importer pages and revoked-inventory cleanup, offline."""
import json
import unittest
from datetime import datetime,timezone

from telethon import functions,types,errors
from telyx.config import AccountAccess
from telyx.native_invites import invite_ref
from telyx.peers import peer_id
from test_peer_contexts import ContextTests,CHANNEL,HUMAN

STAMP=datetime(2026,12,3,tzinfo=timezone.utc)


class InviteHistoryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def fixture(self,mode="normal",count=105):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        rows=[types.ChatInviteExported(f"https://t.me/+fixture_history_{i}",admin,STAMP,revoked=revoked)
              for i,(admin,revoked) in enumerate(((101,False),(101,True),(101,True),
                                                  (HUMAN.id,False),(HUMAN.id,True)))]
        calls,writes=[],[]
        users=[types.User(id=1000+i,access_hash=5000+i,first_name="Synthetic") for i in range(count)]
        async def native(req):
            calls.append(req)
            self.assertEqual(peer_id(req.peer),peer_id(CHANNEL))
            bytes(req)
            if isinstance(req,functions.messages.GetAdminsWithInvitesRequest):
                return types.messages.ChatAdminsWithInvites([
                    types.ChatAdminWithInvites(101,1,2),types.ChatAdminWithInvites(HUMAN.id,1,1)],[])
            if isinstance(req,functions.messages.GetExportedChatInvitesRequest):
                if mode=="readback_lost" and writes:
                    raise ConnectionError()
                admin=101 if isinstance(req.admin_id,types.InputUserSelf) else req.admin_id.user_id
                matching=[r for r in rows if r.admin_id==admin and bool(r.revoked)==bool(req.revoked)]
                start=next((i+1 for i,r in enumerate(matching) if r.link==req.offset_link),0)
                return types.messages.ExportedChatInvites(len(matching),matching[start:start+req.limit],[])
            if isinstance(req,functions.messages.GetChatInviteImportersRequest):
                self.assertIn(req.link,[row.link for row in rows])
                start=0 if isinstance(req.offset_user,types.InputUserEmpty) else (
                    next(i for i,u in enumerate(users) if u.id==req.offset_user.user_id)+1)
                page=users[start:start+req.limit]
                if start:
                    self.assertEqual(req.offset_date,STAMP)
                members=[types.ChatInviteImporter(u.id,STAMP,requested=req.requested,
                         approved_by=None if req.requested else HUMAN.id) for u in page]
                if mode=="wrong_mode" and members:
                    members[0].requested=not bool(req.requested)
                return types.messages.ChatInviteImporters(len(users),members,page)
            if isinstance(req,(functions.messages.DeleteExportedChatInviteRequest,
                               functions.messages.DeleteRevokedExportedChatInvitesRequest)):
                writes.append(req)
                if mode=="rejected":
                    raise errors.ChatAdminRequiredError(None)
                if mode=="lost":
                    raise ConnectionError()
                if mode=="false_ack":
                    return False
                if mode!="unchanged":
                    if isinstance(req,functions.messages.DeleteExportedChatInviteRequest):
                        row=next(row for row in rows if row.link==req.link)
                        self.assertTrue(row.revoked)
                        rows.remove(row)
                    else:
                        admin=101 if isinstance(req.admin_id,types.InputUserSelf) else req.admin_id.user_id
                        rows[:]=[r for r in rows if not (r.admin_id==admin and r.revoked)]
                return True
            raise AssertionError(type(req))
        self.client.side_effect=native
        return rows,calls,writes,users

    async def test_importers_native_modes_and_exact_pagination(self):
        rows,calls,_,users=self.fixture()
        for mode in ("joined","pending","expired_subscription"):
            result=await self.call("channel","invite_admin_importers",invite_ref=invite_ref(rows[0]),
                                   mode=mode,offset=99,limit=5)
            self.assertTrue(result["ok"],result)
            value=result["result"]
            self.assertEqual(value["invite_ref"],invite_ref(rows[0]))
            self.assertEqual([r["participant_id"] for r in value["participants"]],[u.id for u in users[99:104]])
            self.assertFalse(value["complete"])
            self.assertEqual(value["next_offset"],104)
            self.assertNotIn("fixture_history_",json.dumps(result))
            pages=[req for req in calls if isinstance(req,functions.messages.GetChatInviteImportersRequest)][-2:]
            self.assertEqual([req.limit for req in pages],[100,4])
            for req in pages:
                self.assertEqual(bool(req.requested),mode=="pending")
                self.assertEqual(bool(req.subscription_expired),mode=="expired_subscription")
                self.assertEqual(req.link,rows[0].link)
        result=await self.call("channel","invite_admin_importers",invite_ref=invite_ref(rows[1]),
                               revoked=True,offset=104,limit=10)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["complete"])
        self.assertEqual(result["result"]["participants"][0]["participant_id"],users[-1].id)

    async def test_owners_and_importer_evidence_respects_existing_grant(self):
        rows,calls,_,users=self.fixture(count=3)
        scope={"network":"main","account":"alice","target":"channel"}
        plan={"run_id":"importers","steps":[
            {"id":"owners","action":"invite_admin_owners","scope":scope,"args":{}},
            {"id":"members","action":"invite_admin_importers","scope":scope,
             "args":{"invite_ref":invite_ref(rows[0])}}]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertNotIn("fixture_history_",json.dumps(result))
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["scenario_run","scenario_status","invite_admin_owners","invite_admin_importers"],
            peer_ids=[peer_id(CHANNEL),101,users[0].id])
        owners=await self.call("channel","invite_admin_owners")
        self.assertEqual(owners["result"]["administrators"],
                         [{"admin_id":101,"invites_count":1,"revoked_invites_count":2}])
        filtered=await self.call("channel","invite_admin_importers",invite_ref=invite_ref(rows[0]))
        self.assertTrue(filtered["ok"],filtered)
        visible=filtered["result"]["participants"]
        self.assertEqual(len(visible),1)
        self.assertEqual(visible[0]["participant_id"],users[0].id)
        self.assertNotIn("approved_by",visible[0])
        self.assertTrue(visible[0]["approver_outside_grant"])
        replay=await self.core.dispatch("scenario_run",plan)
        self.assertFalse(replay["ok"],replay)
        self.assertEqual(replay["error"]["kind"],"authority_peer_denied")
        before=len(calls)
        denied=await self.call("channel","invite_admin_importers",invite_ref=invite_ref(rows[-1]),
                               admin_id=HUMAN.id,revoked=True)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(len(calls),before)

    async def test_delete_and_bulk_cleanup_preserve_active_and_other_admin(self):
        rows,_,writes,_=self.fixture()
        active=rows[0]
        removed=rows[1]
        other_active=rows[3]
        other_revoked=rows[4]
        args={"operation_id":"delete","invite_ref":invite_ref(removed)}
        result=await self.call("channel","invite_admin_delete",**args)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["deleted"])
        self.assertEqual(await self.call("channel","invite_admin_delete",**args),result)
        self.assertEqual(len(writes),1)
        invalid=await self.call("channel","invite_admin_delete",operation_id="active",invite_ref=invite_ref(active))
        self.assertFalse(invalid["ok"],invalid)
        self.assertEqual(len(writes),1)
        bulk=await self.call("channel","invite_admin_clear_revoked",operation_id="bulk")
        self.assertTrue(bulk["ok"],bulk)
        self.assertTrue(bulk["result"]["revoked_inventory_empty"])
        self.assertEqual(rows,[active,other_active,other_revoked])
        noop=await self.call("channel","invite_admin_clear_revoked",operation_id="noop")
        self.assertEqual(noop["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),2)
        other=await self.call("channel","invite_admin_clear_revoked",operation_id="other",admin_id=HUMAN.id)
        self.assertTrue(other["ok"],other)
        self.assertEqual(rows,[active,other_active])
        self.assertEqual(writes[-1].admin_id.user_id,HUMAN.id)
        self.assertNotIn("fixture_history_",json.dumps([result,bulk,other]))
        for path in self.state.glob("journal.sqlite3*"):
            self.assertNotIn(b"fixture_history_",path.read_bytes())

    async def test_cleanup_unknown_outcomes_and_provider_rejection(self):
        for mode in ("lost","readback_lost","unchanged","false_ack","rejected"):
            rows,_,writes,_=self.fixture(mode)
            args={"operation_id":mode,"invite_ref":invite_ref(rows[1])}
            result=await self.call("channel","invite_admin_delete",**args)
            self.assertEqual(result["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown",result)
            self.assertEqual(await self.call("channel","invite_admin_delete",**args),result)
            self.assertEqual(len(writes),1)
            self.assertNotIn("fixture_history_",json.dumps(result))
        rows,_,writes,_=self.fixture("unchanged")
        result=await self.call("channel","invite_admin_clear_revoked",operation_id="bulk-unknown")
        self.assertEqual(result["outcome"],"outcome_unknown",result)
        self.assertEqual(len(writes),1)

    async def test_wrong_mode_readonly_and_missing_inventory(self):
        rows,_,writes,_=self.fixture("wrong_mode")
        result=await self.call("channel","invite_admin_importers",invite_ref=invite_ref(rows[0]))
        self.assertTrue(result["ok"],result)
        self.assertFalse(result["result"]["complete"])
        self.assertEqual(result["result"]["reason"],"invite_importer_snapshot_incomplete")
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        result=await self.call("channel","invite_admin_delete",operation_id="denied",invite_ref=invite_ref(rows[1]))
        self.assertEqual(result["error"]["kind"],"authority_method_denied")
        self.assertEqual(writes,[])


del ContextTests
