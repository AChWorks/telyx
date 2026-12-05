# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import signal
import struct
import sys
import tempfile
import termios
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import uvicorn
from telethon import errors, functions, types
from telethon.sessions import MemorySession

from telyx.config import TelyxError
from telyx.core import Core
from telyx.enrollment import EnrollmentClient, TestEnrollmentClient, enroll_existing
from telyx.local_api import PrivateSocket, api_app
from telyx.operator import Operator
from telyx.recovery import Recovery
from telyx.terminal import EndInput
from fixture_core import FakeSession, SCOPE, config, private_write
from fixture_terminal import scripted


class NativeMigrationTests(unittest.IsolatedAsyncioTestCase):
    def client(self):
        client = EnrollmentClient(MemorySession(), 1, "synthetic",
                                  request_retries=0, flood_sleep_threshold=0,
                                  raise_last_call_error=True)
        client.session.set_dc(2, "127.0.0.1", 443)
        client._authorized = False
        # Keep the real native __call__, _call, _switch_dc, SendCode request
        # and session transitions. Replace only provider I/O.
        client._get_dc = AsyncMock(side_effect=lambda dc: SimpleNamespace(
            id=dc, ip_address="127.0.0.1", port=443))
        client._disconnect = AsyncMock()
        client.connect = AsyncMock()
        return client

    async def test_explicit_native_migration_continues_exact_rejected_request(self):
        for error_type in (errors.PhoneMigrateError, errors.NetworkMigrateError, errors.UserMigrateError):
            with self.subTest(error_type=error_type.__name__):
                client = self.client()
                sent = []
                def send(req, **kwargs):
                    future = asyncio.get_running_loop().create_future()
                    if isinstance(req, functions.help.GetConfigRequest):
                        future.set_result(SimpleNamespace(test_mode=False))
                        return future
                    sent.append((req, client.session.dc_id))
                    if len(sent) == 1:
                        future.set_exception(error_type(request=req, capture=4))
                    else:
                        future.set_result(types.auth.SentCode(
                            type=types.auth.SentCodeTypeApp(length=5), phone_code_hash="synthetic-hash"))
                    return future
                client._sender.send = Mock(side_effect=send)
                result = await client.send_code_request("+10000000000")
                self.assertEqual(result.phone_code_hash, "synthetic-hash")
                self.assertEqual([dc for _, dc in sent], [2, 4])
                self.assertIs(sent[0][0], sent[1][0])
                self.assertIsInstance(sent[0][0], functions.auth.SendCodeRequest)
                client._get_dc.assert_awaited_once_with(4)
                client.connect.assert_awaited_once()
                client._disconnect.assert_awaited_once()

    async def test_wrong_network_after_native_redirect_prevents_auth_retry(self):
        for cls, wrong_network in ((EnrollmentClient, True), (TestEnrollmentClient, False)):
            with self.subTest(network=cls.network):
                client = cls(MemorySession(), 1, "synthetic",
                             request_retries=0, flood_sleep_threshold=0,
                             raise_last_call_error=True)
                client.session.set_dc(2, "127.0.0.1", 443)
                client._authorized = False
                client._get_dc = AsyncMock(return_value=SimpleNamespace(
                    id=3, ip_address="127.0.0.1", port=443))
                client._disconnect = AsyncMock()
                client.connect = AsyncMock()
                sent = []
                def send(req, **kwargs):
                    future = asyncio.get_running_loop().create_future()
                    if isinstance(req, functions.help.GetConfigRequest):
                        future.set_result(SimpleNamespace(test_mode=wrong_network))
                    else:
                        sent.append(req)
                        future.set_exception(errors.PhoneMigrateError(request=req, capture=3))
                    return future
                client._sender.send = Mock(side_effect=send)
                with self.assertRaisesRegex(TelyxError, "network_mismatch"):
                    await client.send_code_request("+10000000000")
                self.assertEqual(len(sent), 1)
                self.assertEqual(client.session.dc_id, 3)

    async def test_native_auth_restart_is_not_automatically_repeated(self):
        client = self.client()
        def send(req, **kwargs):
            future = asyncio.get_running_loop().create_future()
            future.set_exception(errors.AuthRestartError(request=req))
            return future
        client._sender.send = Mock(side_effect=send)
        with self.assertRaises(errors.AuthRestartError):
            await client.send_code_request("+10000000000")
        self.assertEqual(client._sender.send.call_count, 1)

    async def test_ambiguous_native_request_is_not_repeated_after_migration(self):
        for migrate in (False, True):
            with self.subTest(migrate=migrate):
                client = self.client()
                sent = []
                def send(req, **kwargs):
                    future = asyncio.get_running_loop().create_future()
                    if isinstance(req, functions.help.GetConfigRequest):
                        future.set_result(SimpleNamespace(test_mode=False))
                        return future
                    sent.append(req)
                    if migrate and len(sent) == 1:
                        future.set_exception(errors.PhoneMigrateError(request=req, capture=4))
                    else:
                        future.set_exception(TimeoutError("synthetic lost response"))
                    return future
                client._sender.send = Mock(side_effect=send)
                with self.assertRaises(TimeoutError):
                    await client.send_code_request("+10000000000")
                self.assertEqual(len(sent), 2 if migrate else 1)
                self.assertTrue(all(isinstance(req, functions.auth.SendCodeRequest) for req in sent))
                self.assertEqual(client.connect.await_count, int(migrate))

    async def test_native_server_error_and_authorized_redirect_are_not_repeated(self):
        for kind in ("server", "authorized"):
            with self.subTest(kind=kind):
                client = self.client()
                client._authorized = kind == "authorized"
                def send(req, **kwargs):
                    future = asyncio.get_running_loop().create_future()
                    error = (errors.ServerError(request=req, message="synthetic")
                             if kind == "server" else errors.PhoneMigrateError(request=req, capture=4))
                    future.set_exception(error)
                    return future
                client._sender.send = Mock(side_effect=send)
                with patch("telethon.client.users.asyncio.sleep", new=AsyncMock()):
                    with self.assertRaises((errors.ServerError, errors.PhoneMigrateError)):
                        await client.send_code_request("+10000000000")
                self.assertEqual(client._sender.send.call_count, 1)
                client.connect.assert_not_awaited()


class EnrollmentRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.api = self.state / "api.json"
        private_write(self.api, {"api_id": 1, "api_hash": "synthetic"})
        self.client = AsyncMock()
        self.client.return_value = SimpleNamespace(test_mode=False)
        self.client.get_me.return_value = SimpleNamespace(id=101, bot=False)
        self.client.send_code_request.return_value = SimpleNamespace(phone_code_hash="synthetic")
        self.factory = Mock(return_value=self.client)

    async def test_async_cancellation_at_provider_waits_preserves_locator(self):
        for stage in ("send_code_request", "sign_in", "get_me"):
            with self.subTest(stage=stage):
                self.client.reset_mock()
                entered = asyncio.Event()
                async def delayed(*args, **kwargs):
                    entered.set()
                    await asyncio.Future()
                member = getattr(self.client, stage)
                member.side_effect = delayed
                terminal = Mock()
                terminal.secret.side_effect = ["+10000000000", "synthetic-code"]
                task = asyncio.create_task(enroll_existing(self.state, self.api, terminal, network="main", factory=self.factory))
                await asyncio.wait_for(entered.wait(), 5)
                task.cancel()
                with self.assertRaisesRegex(TelyxError, "enrollment_cancelled") as caught:
                    await task
                session = caught.exception.details["retained_session"]
                self.assertTrue(Path(session).is_file())
                entries, invalid = Recovery(self.state).records("enrollment")
                self.assertEqual(invalid, 0)
                self.assertEqual(len(entries), 1)
                path, record = entries[0]
                self.assertEqual(record, {"kind": "enrollment", "network": "main", "session": session, "api_file": str(self.api.resolve())})
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.client.disconnect.assert_awaited_once()
                self.client.send_code_request.assert_awaited_once()
                self.assertEqual(self.client.sign_in.await_count, 0 if stage == "send_code_request" else 1)
                member.side_effect = None
                Recovery(self.state).forget(path)

    async def test_locator_publication_failure_preserves_session_without_login(self):
        for committed in (False,True):
            self.client.reset_mock()
            terminal=Mock()
            terminal.secret.return_value="+10000000000"
            remember=Recovery.remember
            def fail(record,*args,**kwargs):
                if committed:
                    remember(record,*args,**kwargs)
                raise OSError("private recovery failure")
            with patch.object(Recovery,"remember",fail):
                with self.assertRaisesRegex(TelyxError,"enrollment_recovery_unconfirmed") as caught:
                    await enroll_existing(self.state,self.api,terminal,network="main",factory=self.factory)
            details=caught.exception.details
            self.assertFalse(details["login_submitted"])
            self.assertNotIn("private recovery failure",str(details))
            session=Path(details["retained_session"])
            self.assertTrue(session.is_file())
            self.client.send_code_request.assert_not_awaited()
            self.client.sign_in.assert_not_awaited()
            self.client.disconnect.assert_awaited_once()
            entries,invalid=Recovery(self.state).records("enrollment")
            self.assertEqual(invalid,0)
            self.assertEqual(len(entries),int(committed))
            if committed:
                self.assertEqual(entries[0][1]["session"],str(session))
                Recovery(self.state).forget(entries[0][0])

    async def test_immediate_native_authorization_and_identity_mismatch(self):
        from telyx.config import FileLease
        terminal=Mock()
        terminal.secret.return_value="+10000000000"
        for acknowledged,kind in ((types.auth.Authorization(types.User(101,is_self=True)),None),
            (types.auth.Authorization(types.User(999,is_self=True)),"enrollment_identity_mismatch"),
            (types.auth.Authorization(types.UserEmpty(101)),"enrollment_identity_mismatch"),
            (types.auth.AuthorizationSignUpRequired(),"enrollment_existing_account_required")):
            self.client.reset_mock()
            self.client.send_code_request.return_value=types.auth.SentCodeSuccess(acknowledged)
            if kind:
                with self.assertRaisesRegex(TelyxError,kind) as caught:
                    await enroll_existing(self.state,self.api,terminal,network="main",factory=self.factory)
                session=caught.exception.details["retained_session"]
            else:
                session,uid=await enroll_existing(self.state,self.api,terminal,network="main",factory=self.factory)
                self.assertEqual(uid,101)
            self.client.sign_in.assert_not_awaited()
            self.client.send_code_request.assert_awaited_once()
            self.client.disconnect.assert_awaited_once()
            FileLease(Path(session)).close()
            self.assertTrue(Path(session).is_file())
            Recovery(self.state).forget_session("main",session)


class RegistrationRecoveryTests(unittest.TestCase):
    def test_termination_between_verified_login_and_registry_registration(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            private_write(state / "api.json", {"api_id": 1, "api_hash": "synthetic"})
            client = AsyncMock()
            client.return_value = SimpleNamespace(test_mode=False)
            client.get_me.return_value = SimpleNamespace(id=101, bot=False)
            client.send_code_request.return_value = SimpleNamespace(phone_code_hash="synthetic")
            t, output = scripted("1\n1\n1\nalice\n2\napi.json\n1\n", tty=True)
            t.secret = Mock(side_effect=["+10000000000", "synthetic-code"])
            op = Operator(state, t)
            async def login(*args, **kwargs):
                return await enroll_existing(*args, **kwargs, factory=Mock(return_value=client))
            with patch("telyx.enrollment.enroll_existing", side_effect=login), \
                 patch.object(op, "add_account", side_effect=EndInput):
                self.assertEqual(op.run(enroll=True), 0)
            [(path, record)], invalid = Recovery(state).records("enrollment")
            self.assertEqual(invalid, 0)
            self.assertTrue(Path(record["session"]).is_file())
            self.assertIn(record["session"], output.getvalue().split("\x1b[?1049l")[-1].replace("\n", ""))
            self.assertFalse((state / "config.json").exists())
            client.send_code_request.assert_awaited_once()
            client.sign_in.assert_awaited_once()
            client.disconnect.assert_awaited_once()
            # Reopen via the existing adoption flow. No additional native login.
            t, output = scripted(f"1\n2\nalice\n2\napi.json\n{record['session']}\n0\n")
            self.assertEqual(Operator(state, t).run(enroll=True), 0)
            self.assertIn("Session for verification/adoption", output.getvalue())
            registry = json.loads((state / "config.json").read_text())
            self.assertEqual(registry["accounts"]["alice"]["session_file"], record["session"])
            # Offline adoption is not verification. Keep the exact private
            # recovery reference through rejection and clear only on success.
            self.assertTrue(path.exists())
            verify = Operator(state, scripted("\n")[0])
            with patch.object(verify, "ready"), \
                 patch.object(verify, "select_account", return_value=("alice", {"network": "main"})), \
                 patch.object(verify, "report"), \
                 patch.object(verify, "call", return_value={"ok": False, "error": {"kind": "network_mismatch"}}):
                verify.verify_account()
            self.assertTrue(path.exists())
            with patch.object(verify, "ready"), \
                 patch.object(verify, "select_account", return_value=("alice", {"network": "main"})), \
                 patch.object(verify, "report"), \
                 patch.object(verify, "call", return_value={"ok": True, "result": {"user_id": 101}}):
                verify.verify_account()
            self.assertFalse(path.exists())
            self.assertTrue(Path(record["session"]).is_file())


class TerminationRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def check_termination(self, kind):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            config(state)
            core = Core(state, adapter=FakeSession)
            listener = PrivateSocket(state / "api.sock")
            app = api_app(core)
            entered, release = asyncio.Event(), asyncio.Event()
            delayed_path = "/v1/send" if kind == "operation" else "/v1/scenario_run"
            async def delayed_app(scope, receive, send):
                async def send_delayed(message):
                    if scope.get("path") == delayed_path and message["type"] == "http.response.start":
                        entered.set()
                        await release.wait()
                    await send(message)
                await app(scope, receive, send_delayed)
            server = uvicorn.Server(uvicorn.Config(delayed_app, lifespan="off",
                                                  log_level="warning", access_log=False))
            server_task = asyncio.create_task(server.serve(sockets=[listener.sock]))
            proc = reopened = None
            master = slave = None
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        self.assertFalse(server_task.done())
                        await asyncio.sleep(.02)
                master, slave = pty.openpty()
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
                os.set_blocking(master, False)
                env = {**os.environ, "TERM": "xterm-256color"}
                args = [sys.executable, "-m", "telyx.cli", "--state", str(state), "interactive"]
                proc = await asyncio.create_subprocess_exec(*args, stdin=slave, stdout=slave, stderr=slave, env=env)
                os.close(slave)
                slave = None
                rendered = bytearray()
                def drain():
                    while True:
                        try:
                            data = os.read(master, 65536)
                        except BlockingIOError:
                            break
                        except OSError as exc:
                            if exc.errno == errno.EIO:
                                break
                            raise
                        if not data:
                            break
                        rendered.extend(data)
                async with asyncio.timeout(10):
                    while b"Choose an option" not in rendered:
                        drain()
                        self.assertIsNone(proc.returncode)
                        await asyncio.sleep(.02)
                if kind == "operation":
                    inputs = "8\n1\n1\n3\n2\n1\nsynthetic-payload\n"
                else:
                    plan = state / "plan.json"
                    plan.write_text(json.dumps({"run_id": "retained-run", "steps": [
                        {"id": "send", "action": "send", "scope": SCOPE,
                         "args": {"text": "synthetic-payload"}}]}))
                    inputs = f"4\n1\n{plan}\n"
                os.write(master, inputs.encode())
                await asyncio.wait_for(entered.wait(), 10)
                [(path, record)], invalid = Recovery(state).records(kind)
                self.assertEqual(invalid, 0)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                self.assertNotIn("synthetic-payload", path.read_text())
                sent = list(core.sessions["alice"].sent)
                self.assertEqual(len(sent), 1)
                if kind == "operation":
                    self.assertEqual(record, {"kind": "operation", **SCOPE, "operation_id": sent[0]})
                else:
                    self.assertEqual(record, {"kind": "scenario", "run_id": "retained-run"})
                # Provider effect and durable journal already exist. Response is
                # withheld while the actual interactive child is terminated.
                proc.send_signal(signal.SIGTERM if kind == "operation" else signal.SIGHUP)
                await asyncio.wait_for(proc.wait(), 10)
                drain()
                self.assertEqual(proc.returncode, 0, rendered.decode(errors="replace"))
                self.assertIn(b"\x1b[?1049h", rendered)
                self.assertIn(b"\x1b[?1049l", rendered)
                self.assertIn(b"Saved recovery reference:", rendered.split(b"\x1b[?1049l")[-1])
                self.assertTrue(path.exists())
                release.set()
                # No selected active scope in the reopened client. It must
                # resolve the exact saved locator through read-only lookup.
                reopened = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.PIPE,
                           stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
                inp = b"6\n3\n1\n\n0\n" if kind == "operation" else b"4\n2\n1\n\n0\n"
                stdout, stderr = await asyncio.wait_for(reopened.communicate(inp), 10)
                self.assertEqual(reopened.returncode, 0, stderr.decode(errors="replace"))
                self.assertIn(b"Completed successfully.", stdout)
                locator = record["operation_id"] if kind == "operation" else record["run_id"]
                self.assertIn(locator.encode(), stdout)
                self.assertFalse(path.exists())
                self.assertEqual(core.sessions["alice"].sent, sent)
                self.assertTrue((state / "api.sock").exists())
            finally:
                release.set()
                for child in (proc, reopened):
                    if child is not None and child.returncode is None:
                        child.kill()
                        await child.wait()
                if master is not None:
                    os.close(master)
                if slave is not None:
                    os.close(slave)
                server.should_exit = True
                try:
                    await asyncio.wait_for(server_task, 10)
                finally:
                    listener.close()
                    await core.close()

    async def test_terminated_operation_is_reconciled_from_saved_scope(self):
        await self.check_termination("operation")

    async def test_hung_up_scenario_is_reconciled_from_saved_run_id(self):
        await self.check_termination("scenario")
