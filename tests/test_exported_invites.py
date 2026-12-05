# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import json
import unittest
from datetime import datetime, timezone
from telethon import functions, types
from telyx.config import AccountAccess
from telyx.native_invites import invite_ref
from telyx.peers import peer_id
from test_peer_contexts import ContextTests, CHANNEL, HUMAN


class ExportedInviteTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def fixture(self,mode="normal",count=0,admin=101):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        stamp=datetime(2026,12,3,tzinfo=timezone.utc)
        rows=[types.ChatInviteExported(f"https://t.me/+privatefixture{i}",admin,stamp,title="fixture")
              for i in range(count)]
        calls=[]
        async def native(req):
            calls.append(req)
            self.assertEqual(peer_id(req.peer),peer_id(CHANNEL))
            if isinstance(req,functions.messages.GetExportedChatInvitesRequest):
                actual=101 if isinstance(req.admin_id,types.InputUserSelf) else req.admin_id.user_id
                matches=[r for r in rows if bool(r.revoked)==bool(req.revoked) and r.admin_id==actual]
                start=next((i+1 for i,r in enumerate(matches) if r.link==req.offset_link),0)
                return types.messages.ExportedChatInvites(len(matches),matches[start:start+req.limit],[])
            if isinstance(req,functions.messages.ExportChatInviteRequest):
                row=types.ChatInviteExported("https://t.me/+createdprivatefixture",101,stamp,
                    request_needed=req.request_needed,expire_date=req.expire_date,
                    usage_limit=req.usage_limit,title=req.title)
                rows.append(row)
                if mode=="lost":
                    raise ConnectionError()
                return row
            if isinstance(req,functions.messages.GetExportedChatInviteRequest):
                if mode=="readback":
                    raise ConnectionError()
                row=next(r for r in rows if r.link==req.link)
                return types.messages.ExportedChatInvite(row,[])
            if isinstance(req,functions.messages.EditExportedChatInviteRequest):
                row=next(r for r in rows if r.link==req.link)
                if req.revoked:
                    row.revoked=True
                    if mode=="replace":
                        replacement=types.ChatInviteExported("https://t.me/+replacementprivatefixture",101,stamp)
                        rows.append(replacement)
                        return types.messages.ExportedChatInviteReplaced(row,replacement,[])
                for name in ("title","usage_limit","expire_date","request_needed"):
                    val=getattr(req,name)
                    if val is not None:
                        setattr(row,name,val if name!="expire_date" or val!=0 else None)
                return types.messages.ExportedChatInvite(row,[])
            raise AssertionError(type(req))
        self.client.side_effect=native
        return rows,calls

    async def test_create_list_edit_reveal_revoke_and_replay_without_secret_in_evidence(self):
        rows,calls=self.fixture()
        args={"operation_id":"create-invite","title":"Private fixture","usage_limit":9}
        result=await self.call("channel","invite_admin_create",**args)
        self.assertTrue(result["ok"],result)
        ref=result["result"]["invite"]["invite_ref"]
        self.assertEqual(ref,invite_ref(rows[0]))
        self.assertEqual(await self.call("channel","invite_admin_create",**args),result)
        listed=await self.call("channel","invite_admin_list")
        self.assertEqual(listed["result"]["invites"][0]["invite_ref"],ref)
        revealed=await self.call("channel","invite_admin_link",invite_ref=ref)
        self.assertEqual(revealed["result"]["link"],rows[0].link)
        patch={"operation_id":"edit-invite","invite_ref":ref,"title":"Updated","usage_limit":5}
        edited=await self.call("channel","invite_admin_edit",**patch)
        self.assertTrue(edited["ok"],edited)
        self.assertEqual(edited["result"]["invite"]["title"],"Updated")
        self.assertEqual(edited["result"]["invite"]["usage_limit"],5)
        revoke={"operation_id":"revoke-invite","invite_ref":ref}
        revoked=await self.call("channel","invite_admin_revoke",**revoke)
        self.assertTrue(revoked["ok"],revoked)
        self.assertTrue(revoked["result"]["invite"]["revoked"])
        self.assertEqual(await self.call("channel","invite_admin_revoke",**revoke),revoked)
        self.assertEqual(sum(isinstance(c,functions.messages.ExportChatInviteRequest) for c in calls),1)
        self.assertEqual(sum(isinstance(c,functions.messages.EditExportedChatInviteRequest) for c in calls),2)
        self.assertNotIn("createdprivatefixture",json.dumps([result,listed,edited,revoked]))
        self.assertNotIn(b"createdprivatefixture",(self.state/"journal.sqlite3").read_bytes())
        for wal in self.state.glob("journal.sqlite3-*"):
            self.assertNotIn(b"createdprivatefixture",wal.read_bytes())

    async def test_pagination_and_exact_admin_grants(self):
        rows,calls=self.fixture(count=205,admin=HUMAN.id)
        result=await self.call("channel","invite_admin_list",admin_id=HUMAN.id,offset=100,limit=105)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["complete"])
        self.assertEqual(len(result["result"]["invites"]),105)
        self.assertEqual(len(calls),3)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["invite_admin_list","invite_admin_link"],peer_ids=[peer_id(CHANNEL)])
        denied=await self.call("channel","invite_admin_link",admin_id=HUMAN.id,invite_ref=invite_ref(rows[-1]))
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(len(calls),3)

    async def test_creation_lost_or_unverified_is_never_repeated(self):
        for mode in ("lost","readback"):
            with self.subTest(mode=mode):
                _,calls=self.fixture(mode)
                args={"operation_id":mode}
                result=await self.call("channel","invite_admin_create",**args)
                self.assertEqual(result["outcome"],"outcome_unknown",result)
                self.assertEqual(await self.call("channel","invite_admin_create",**args),result)
                self.assertEqual(sum(isinstance(c,functions.messages.ExportChatInviteRequest) for c in calls),1)
                self.assertNotIn("createdprivatefixture",json.dumps(result))

    async def test_revocation_replacement_has_verified_reference(self):
        rows,_=self.fixture("replace",count=1)
        ref=invite_ref(rows[0])
        result=await self.call("channel","invite_admin_revoke",operation_id="replace",invite_ref=ref)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["invite"]["revoked"])
        self.assertEqual(result["result"]["replacement"]["invite_ref"],invite_ref(rows[-1]))
        self.assertNotIn("replacementprivatefixture",json.dumps(result))


del ContextTests
