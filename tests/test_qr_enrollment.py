# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Synthetic native QR acceptance; never create or scan a real login token."""
import asyncio
import base64
from datetime import datetime,timedelta,timezone
import os
from pathlib import Path
import pty
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,Mock,patch

import qrcode
from telethon import errors,events,functions,types
from telethon.sessions import MemorySession
from telyx.config import FileLease,TelyxError
from telyx.enrollment import enroll_existing,EnrollmentClient,TestEnrollmentClient,TEST_DC
from telyx.operator import Operator
from telyx.qr_enrollment import login_matrix,qr_login
from telyx.recovery import Recovery
from telyx.terminal import Back,EndInput,Terminal
from fixture_core import private_write
from fixture_terminal import scripted

TOKEN=b"synthetic-qr-fixture-not-a-real-login"
NEXT=b"synthetic-next-fixture"
USER=types.User(101,is_self=True)
SUCCESS=types.auth.LoginTokenSuccess(types.auth.Authorization(USER))


def token(value=TOKEN,seconds=30):
    return types.auth.LoginToken(datetime.now(timezone.utc)+timedelta(seconds=seconds),value)


class QRNativeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state=Path(self.temp.name)
        self.api=self.state/"api.json"
        private_write(self.api,{"api_id":1,"api_hash":"synthetic-private-api"})
        self.network="main"
        self.client=AsyncMock()
        self.client.api_id=1
        self.client.api_hash="synthetic-private-api"
        self.client.session=Mock()
        self.client.get_me.return_value=USER
        self.client.add_event_handler=Mock(side_effect=self.register)
        self.client.remove_event_handler=Mock(side_effect=self.remove)
        self.client._switch_dc=AsyncMock()
        self.client._on_login=AsyncMock(return_value=USER)
        self.factory=Mock(return_value=self.client)
        self.terminal=Mock()
        self.terminal.wait_login_qr=AsyncMock(side_effect=self.accept)
        self.calls=[]
        self.responses=[]
        self.handler=None
        self.client.side_effect=self.native
        self.client.send_code_request=AsyncMock(side_effect=AssertionError("phone path"))
        self.client.sign_in=AsyncMock(return_value=USER)

    def register(self,handler,builder):
        self.assertIsNone(self.handler)
        self.assertIsInstance(builder,events.Raw)
        self.handler=handler

    def remove(self,handler):
        self.assertIs(self.handler,handler)
        self.handler=None

    async def accept(self,matrix,network,event,deadline):
        self.assertEqual(network,self.network)
        self.assertTrue(matrix)
        self.assertGreater(deadline,asyncio.get_running_loop().time())
        await self.handler(types.UpdateLoginToken())
        self.assertTrue(event.is_set())

    async def native(self,req):
        self.calls.append(req)
        if isinstance(req,functions.help.GetConfigRequest):
            return SimpleNamespace(test_mode=self.network=="test")
        self.assertIsNotNone(self.handler)
        rows,invalid=Recovery(self.state).records("enrollment")
        self.assertEqual(invalid,0)
        self.assertEqual(len(rows),1)
        path=Path(rows[0][1]["session"])
        self.assertTrue(path.exists())
        with self.assertRaisesRegex(TelyxError,"session_owner_active"):
            FileLease(path)
        if isinstance(req,functions.auth.ExportLoginTokenRequest):
            self.assertEqual(req.except_ids,[])
            self.assertEqual(req.api_id,1)
        else:
            self.assertIsInstance(req,functions.auth.ImportLoginTokenRequest)
        response=self.responses.pop(0)
        if isinstance(response,BaseException):
            raise response
        if callable(response):
            return await response()
        return response

    async def enroll(self):
        return await enroll_existing(self.state,self.api,self.terminal,network=self.network,
                                     method="qr",factory=self.factory)

    def auth_calls(self):
        return [r for r in self.calls if not isinstance(r,functions.help.GetConfigRequest)]

    def assert_private(self,session):
        self.assertTrue(Path(session).exists())
        self.assertEqual(Path(session).stat().st_mode&0o777,0o600)
        self.assertEqual(Path(session).parent.stat().st_mode&0o777,0o700)
        self.assertIsNone(self.handler)
        self.client.disconnect.assert_awaited_once()
        self.client.send_code_request.assert_not_awaited()
        [(path,row)],invalid=Recovery(self.state).records("enrollment")
        self.assertEqual(invalid,0)
        self.assertEqual(row,{"kind":"enrollment","network":self.network,"session":session,"api_file":str(self.api.resolve())})
        self.assertNotIn(TOKEN.decode(),path.read_text())
        self.assertNotIn("synthetic-private-api",path.read_text())
        self.assertNotIn("tg://login",str(self.terminal.line.call_args_list))
        FileLease(Path(session)).close()

    async def test_main_and_test_native_export_acceptance(self):
        for network in ("main","test"):
            with self.subTest(network=network):
                self.network=network
                self.calls.clear()
                self.client.reset_mock()
                self.terminal.reset_mock()
                self.responses=[token(),SUCCESS]
                session,user=await self.enroll()
                self.assertEqual(user,101)
                self.assertEqual(len(self.auth_calls()),2)
                self.assertIs(self.auth_calls()[0],self.auth_calls()[1])
                self.client._on_login.assert_awaited_once_with(USER)
                self.terminal.wait_login_qr.assert_awaited_once()
                self.terminal.secret.assert_not_called()
                self.assert_private(session)
                if network=="test":
                    self.client.session.set_dc.assert_called_once_with(*TEST_DC)
                self.assertEqual(sum(isinstance(r,functions.help.GetConfigRequest) for r in self.calls),2)
                Recovery(self.state).forget_session(network,session)

    async def test_expiry_refresh_and_early_native_update(self):
        async def during_export():
            await self.handler(types.UpdateLoginToken())
            return token(NEXT)
        seen=[]
        async def expired(matrix,network,event,deadline):
            # Simulate expiry without sleeping on the provider boundary.
            seen.append(matrix)
            self.assertFalse(event.is_set())
        self.terminal.wait_login_qr.side_effect=expired
        self.responses=[token(),during_export,SUCCESS]
        session,uid=await self.enroll()
        self.assertEqual(uid,101)
        self.assertEqual(len(self.auth_calls()),3)
        self.assertEqual(seen,[login_matrix(TOKEN)])
        self.assert_private(session)

    async def test_migration_and_password_on_destination(self):
        self.responses=[token(),types.auth.LoginTokenMigrateTo(4,NEXT),
                        errors.SessionPasswordNeededError(request=None)]
        self.client.sign_in.side_effect=[errors.PasswordHashInvalidError(request=None),USER]
        self.terminal.secret.side_effect=["synthetic-password-wrong","synthetic-password"]
        session,uid=await self.enroll()
        self.assertEqual(uid,101)
        self.client._switch_dc.assert_awaited_once_with(4)
        auth=self.auth_calls()
        self.assertEqual([type(r) for r in auth],[functions.auth.ExportLoginTokenRequest,
            functions.auth.ExportLoginTokenRequest,functions.auth.ImportLoginTokenRequest])
        self.assertEqual(auth[-1].token,NEXT)
        self.client._on_login.assert_not_awaited()
        self.assertEqual(self.client.sign_in.await_count,2)
        self.assertTrue(all(c.args==("Telegram two-step verification password",)
                            for c in self.terminal.secret.call_args_list))
        self.assertNotIn("synthetic-password",str(self.terminal.line.call_args_list))
        self.assert_private(session)

    async def test_direct_success_and_migration_success(self):
        for response in ([SUCCESS],[types.auth.LoginTokenMigrateTo(4,NEXT),SUCCESS]):
            self.client.reset_mock()
            self.terminal.reset_mock()
            self.calls.clear()
            self.responses=list(response)
            session,uid=await self.enroll()
            self.assertEqual(uid,101)
            self.terminal.wait_login_qr.assert_not_awaited()
            self.client._on_login.assert_awaited_once_with(USER)
            self.assert_private(session)
            Recovery(self.state).forget_session("main",session)

    async def test_rejected_wrong_network_migration_never_imports(self):
        self.responses=[types.auth.LoginTokenMigrateTo(4,NEXT)]
        self.client._switch_dc.side_effect=TelyxError("network_mismatch")
        with self.assertRaisesRegex(TelyxError,"network_mismatch") as caught:
            await self.enroll()
        self.assertEqual(len(self.auth_calls()),1)
        self.assert_private(caught.exception.details["retained_session"])

    async def test_wrong_network_before_first_token(self):
        self.client.side_effect=lambda req:SimpleNamespace(test_mode=True)
        with self.assertRaisesRegex(TelyxError,"network_mismatch"):
            await self.enroll()
        self.assertEqual(list(self.state.glob("enrolled-*")),[])
        self.client.add_event_handler.assert_not_called()

    async def test_transport_unknown_never_reexports(self):
        for responses,expected in (([TimeoutError("secret token")],1),
                ([token(),TimeoutError("secret token")],2),
                ([types.auth.LoginTokenMigrateTo(4,NEXT),OSError("secret token")],2)):
            self.client.reset_mock()
            self.calls.clear()
            self.responses=list(responses)
            with self.assertRaisesRegex(TelyxError,"enrollment_unconfirmed") as caught:
                await self.enroll()
            self.assertEqual(len(self.auth_calls()),expected)
            self.assertNotIn("secret token",str(caught.exception.details))
            session=caught.exception.details["retained_session"]
            self.assert_private(session)
            Recovery(self.state).forget_session("main",session)

    async def test_invalid_tokens_and_authorization_are_not_retried(self):
        cases=[([token(b"")],"enrollment_qr_token_unavailable"),
               ([types.auth.LoginToken(None,TOKEN)],"enrollment_qr_expiry_unavailable"),
               ([token(seconds=-1)],"enrollment_qr_expired_response"),
               ([types.auth.LoginTokenMigrateTo(4,NEXT),token()],"enrollment_qr_migration_unconfirmed"),
               ([types.auth.LoginTokenSuccess(types.auth.AuthorizationSignUpRequired())],"enrollment_existing_account_required"),
               ([types.auth.LoginTokenSuccess(types.auth.Authorization(types.User(202,bot=True)))],"authorized_user_required")]
        for responses,kind in cases:
            self.client.reset_mock()
            self.terminal.reset_mock()
            self.calls.clear()
            self.responses=list(responses)
            with self.assertRaisesRegex(TelyxError,kind) as caught:
                await self.enroll()
            self.assertEqual(len(self.auth_calls()),len(responses))
            self.client._on_login.assert_not_awaited()
            self.terminal.wait_login_qr.assert_not_awaited()
            session=caught.exception.details["retained_session"]
            self.assert_private(session)
            Recovery(self.state).forget_session("main",session)

    async def test_native_success_wrong_actor_or_network_retained(self):
        self.responses=[SUCCESS]
        self.client.get_me.return_value=types.User(999,is_self=True)
        with self.assertRaisesRegex(TelyxError,"enrollment_identity_mismatch") as caught:
            await self.enroll()
        self.assert_private(caught.exception.details["retained_session"])

    async def test_cancel_and_eof_keep_original_locator(self):
        for exc in (Back(),EndInput(),asyncio.CancelledError()):
            self.client.reset_mock()
            self.terminal.reset_mock()
            self.calls.clear()
            self.terminal.wait_login_qr.side_effect=exc
            self.responses=[token()]
            if isinstance(exc,EndInput):
                with self.assertRaises(EndInput):
                    await self.enroll()
                session=Recovery(self.state).records("enrollment")[0][0][1]["session"]
            else:
                with self.assertRaisesRegex(TelyxError,"enrollment_cancelled") as caught:
                    await self.enroll()
                session=caught.exception.details["retained_session"]
                self.assertTrue(caught.exception.details["login_submitted"])
            self.assertEqual(len(self.auth_calls()),1)
            self.assert_private(session)
            Recovery(self.state).forget_session("main",session)

    async def test_untrusted_terminal_is_rejected_before_native_client(self):
        self.terminal.require_login_qr.side_effect=ValueError("trusted terminal required")
        with self.assertRaisesRegex(ValueError,"trusted terminal"):
            await self.enroll()
        self.factory.assert_not_called()
        self.assertEqual(list(self.state.glob("enrolled-*")),[])


class NativeSDKQRTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sdk_dc_switch_and_post_login_at_synthetic_provider_boundary(self):
        now=datetime.now(timezone.utc)
        for cls,network in ((EnrollmentClient,"main"),(TestEnrollmentClient,"test")):
            with self.subTest(network=network):
                client=cls(MemorySession(),1,"synthetic",request_retries=0,
                           flood_sleep_threshold=0,raise_last_call_error=True)
                client.session.set_dc(2,"127.0.0.1",443)
                client._authorized=False
                client._get_dc=AsyncMock(return_value=SimpleNamespace(id=4,ip_address="127.0.0.1",port=443))
                client._disconnect=AsyncMock()
                client.connect=AsyncMock()
                user=types.User(101,is_self=True,access_hash=123)
                calls=[]
                def send(req,**kwargs):
                    calls.append((type(req),client.session.dc_id))
                    f=asyncio.get_running_loop().create_future()
                    if isinstance(req,functions.auth.ExportLoginTokenRequest):
                        response=(token() if len(calls)==1 else types.auth.LoginTokenMigrateTo(4,NEXT))
                    elif isinstance(req,functions.help.GetConfigRequest):
                        response=SimpleNamespace(test_mode=network=="test")
                    elif isinstance(req,functions.auth.ImportLoginTokenRequest):
                        self.assertEqual(req.token,NEXT)
                        response=types.auth.LoginTokenSuccess(types.auth.Authorization(user))
                    elif isinstance(req,functions.updates.GetStateRequest):
                        response=types.updates.State(1,1,now,1,0)
                    elif isinstance(req,functions.updates.GetDifferenceRequest):
                        response=types.updates.DifferenceEmpty(now,1)
                    else:
                        raise AssertionError(type(req))
                    f.set_result(response)
                    return f
                client._sender.send=Mock(side_effect=send)
                terminal=Mock()
                async def accepted(matrix,network,event,deadline):
                    # Exercise actual Telethon event registration and raw
                    # event dispatch; no authentication request reaches Telegram.
                    [(callback,builder)]=client.list_event_handlers()
                    self.assertIsInstance(builder,events.Raw)
                    await callback(types.UpdateLoginToken())
                    self.assertTrue(event.is_set())
                terminal.wait_login_qr=AsyncMock(side_effect=accepted)
                result=await qr_login(client,terminal,network)
                self.assertIs(result,user)
                self.assertTrue(client._authorized)
                self.assertEqual(client.session.dc_id,4)
                self.assertEqual(client.list_event_handlers(),[])
                self.assertEqual(calls,[
                    (functions.auth.ExportLoginTokenRequest,2),
                    (functions.auth.ExportLoginTokenRequest,2),
                    (functions.help.GetConfigRequest,4),
                    (functions.auth.ImportLoginTokenRequest,4),
                    (functions.updates.GetStateRequest,4),
                    (functions.updates.GetDifferenceRequest,4)])
                client._get_dc.assert_awaited_once_with(4)
                client._disconnect.assert_awaited_once()
                client.connect.assert_awaited_once()


class QRRenderingTests(unittest.IsolatedAsyncioTestCase):
    def test_matrix_exact_url_and_quiet_zone(self):
        matrix=login_matrix(TOKEN)
        qr=qrcode.QRCode(border=4,error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data("tg://login?token="+base64.urlsafe_b64encode(TOKEN).decode("ascii").rstrip("="))
        qr.make(fit=True)
        self.assertEqual(matrix,qr.get_matrix())
        n=len(matrix)
        self.assertTrue(all(len(row)==n for row in matrix))
        self.assertTrue(all(not v for row in matrix[:4]+matrix[-4:] for v in row))
        self.assertTrue(all(not v for row in matrix for v in row[:4]+row[-4:]))

    def test_terminal_half_blocks_reconstruct_exact_matrix(self):
        matrix=login_matrix(TOKEN)
        n=len(matrix)
        t,out=scripted("",tty=True,columns=100,rows=(n+1)//2+3)
        t.login_qr_frame(matrix,"test")
        rendered=out.getvalue()
        self.assertIn("Test Network",rendered)
        self.assertNotIn("tg://login",rendered)
        self.assertFalse(rendered.endswith("\n"))
        rows=[]
        for line in rendered.split("\r\n")[3:]:
            top,bottom=[],[]
            for item in re.finditer(r"\x1b\[(30|37);(40|47)m(\u2580+)",line):
                count=len(item[3])
                top.extend([item[1]=="30"]*count)
                bottom.extend([item[2]=="40"]*count)
            self.assertEqual(len(top),n)
            rows.extend([top,bottom])
        self.assertEqual(rows[:n],matrix)
        self.assertTrue(all(not v for v in rows[-1]))
        tiny,small=scripted("",tty=True,columns=20,rows=10)
        tiny.login_qr_frame(matrix,"test")
        self.assertIn("Resize terminal",small.getvalue())
        self.assertNotIn("\u2580",small.getvalue())

    async def test_actual_tty_accept_resize_and_cancel(self):
        master,slave=pty.openpty()
        stdin=os.fdopen(os.dup(slave),"r",encoding="utf-8")
        os.close(slave)
        try:
            _,output=scripted("",tty=True)
            size=[os.terminal_size((20,10))]
            terminal=Terminal(stdin,output,env={"TERM":"xterm-256color"},size=lambda:size[0])
            event=asyncio.Event()
            loop=asyncio.get_running_loop()
            matrix=login_matrix(TOKEN)
            task=asyncio.create_task(terminal.wait_login_qr(matrix,"main",event,loop.time()+5))
            await asyncio.sleep(.05)
            self.assertIn("Resize terminal",output.getvalue())
            size[0]=os.terminal_size((100,35))
            await asyncio.sleep(.6)
            self.assertIn("\u2580",output.getvalue())
            event.set()
            await task
            self.assertTrue(output.getvalue().endswith("\x1b[2J\x1b[H"))
            event.clear()
            task=asyncio.create_task(terminal.wait_login_qr(matrix,"main",event,loop.time()+5))
            await asyncio.sleep(.05)
            os.write(master,b"\n")
            with self.assertRaises(Back):
                await task
            self.assertTrue(output.getvalue().endswith("\x1b[2J\x1b[H"))
            task=asyncio.create_task(terminal.wait_login_qr(matrix,"main",event,loop.time()+.02))
            await task
            self.assertTrue(output.getvalue().endswith("\x1b[2J\x1b[H"))
        finally:
            stdin.close()
            os.close(master)


class QRMenuTests(unittest.TestCase):
    def test_approved_menu_network_first_and_shared_registration(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)
            private_write(state/"api.json",{"api_id":1,"api_hash":"synthetic"})
            terminal,out=scripted("2\n1\n2\nalice\n2\napi.json\n1\n",tty=True,rows=50)
            op=Operator(state,terminal)
            session=state/"new.session"
            session.touch(mode=0o600)
            with patch("telyx.enrollment.enroll_existing",new=AsyncMock(return_value=(str(session),101))) as login, \
                    patch.object(op,"add_account") as register:
                op.enroll_account()
            login.assert_awaited_once()
            self.assertEqual(login.await_args.kwargs,{"network":"test","method":"qr"})
            self.assertEqual(register.call_args.args[:2],("alice","test"))
            self.assertEqual(register.call_args.args[3:],(str(session),101))
            rendered=out.getvalue()
            self.assertLess(rendered.index("Test Network"),rendered.index("Phone code"))
            self.assertLess(rendered.index("Phone code"),rendered.index("QR code"))
            self.assertIn("Scan and approve",rendered)
            self.assertNotIn("Phone and login code are visible",rendered)
