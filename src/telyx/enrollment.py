# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Operator-entered existing-user login, never invoked by API/MCP."""
import asyncio
import os
from pathlib import Path
import shutil
import tempfile

from telethon import errors, functions, types, utils

from .config import FileLease, TelyxError, load_api_config, private_stat
from .diagnostic import exception_details
from .telegram import provider_error
from .native_client import NetworkClient, verify_network
from .terminal import Back, EndInput
from .recovery import Recovery


# Official Telethon 1.x Test DC bootstrap (new sessions only).
# https://docs.telethon.dev/en/stable/developing/test-servers.html
# Subsequent DC selection is provider-directed, not derived from phone numbers.
TEST_DC = (2, "149.154.167.40", 80)


class EnrollmentClient(NetworkClient):
    """Continue only an explicit DC redirect handled by native Telethon.

    With request_retries=0 Telethon switches DC and raises the original
    migration error at the end of its request loop. Reissue that exact
    rejected request only after a completed native switch. Other failures
    (including an ambiguous server/transport outcome) are not retried.
    """
    network = "main"
    # Native Telethon caches DC options on the concrete client class.
    # Keep enrollment caches independent from other client/network classes.
    _config = None
    _cdn_config = None

    async def _switch_dc(self, new_dc):
        await super()._switch_dc(new_dc)
        await verify_network(self, self.network)

    async def send_code_request(self, phone):
        # The high-level SDK helper may request/resend another code on
        # AuthRestartError or expiry. Submit only this explicit native request.
        return await self(functions.auth.SendCodeRequest(
            phone, self.api_id, self.api_hash, types.CodeSettings()))

    async def __call__(self, request, ordered=False, flood_sleep_threshold=None):
        visited = {self.session.dc_id}
        while True:
            try:
                return await super().__call__(request, ordered=ordered,
                                              flood_sleep_threshold=flood_sleep_threshold)
            except (errors.PhoneMigrateError, errors.NetworkMigrateError, errors.UserMigrateError) as exc:
                dc = self.session.dc_id
                if exc.request is not request or dc != exc.new_dc or dc in visited:
                    raise
                visited.add(dc)


class TestEnrollmentClient(EnrollmentClient):
    network = "test"
    _config = None
    _cdn_config = None


async def enter_password(client,terminal):
    while True:
        password=terminal.secret("Telegram two-step verification password")
        try:
            return await client.sign_in(password=password)
        except errors.PasswordHashInvalidError:
            terminal.line("The password was rejected. Try again or cancel.", "error")


async def phone_login(client,terminal,phone):
    sent=await client.send_code_request(phone)
    if isinstance(sent,types.auth.SentCodePaymentRequired):
        raise TelyxError("enrollment_provider_payment_required")
    if isinstance(sent,types.auth.SentCodeSuccess):
        if isinstance(sent.authorization,types.auth.AuthorizationSignUpRequired):
            raise TelyxError("enrollment_existing_account_required")
        if not isinstance(sent.authorization,types.auth.Authorization):
            raise TelyxError("enrollment_authorization_unconfirmed")
        return sent.authorization.user
    if not getattr(sent,"phone_code_hash",None):
        raise TelyxError("enrollment_code_unavailable")
    while True:
        code=terminal.secret("Telegram login code",echo=True)
        if not code.strip():
            terminal.line("Enter the login code or cancel.", "error")
            continue
        try:
            return await client.sign_in(phone=phone,code=code,phone_code_hash=sent.phone_code_hash)
        except errors.PhoneCodeInvalidError:
            terminal.line("The code was rejected. Enter the correct code; no new code was requested.", "error")
        except errors.SessionPasswordNeededError:
            return await enter_password(client,terminal)


async def enroll_existing(state, api_file, terminal, *, network, method="phone", factory=None):
    """Create a unique session, verify identity, and return its local path.

    No automatic registration, code submission by an agent, resend or
    network fallback. A possibly authorized session is retained for
    explicit reconciliation instead of blindly creating another login.
    """
    if network not in ("main", "test"):
        raise TelyxError("account_network_mismatch")
    path = (Path(state) / Path(api_file).expanduser()).absolute()
    private_stat(path)
    path = path.resolve()
    # A saved application cannot be removed during private enrollment.
    # Multiple independent enrollments may share the same application.
    lease = FileLease(path, shared=True)
    try:
        info, held = private_stat(path), os.fstat(lease.fd)
        if (info.st_dev, info.st_ino) != (held.st_dev, held.st_ino):
            raise TelyxError("registry_changed")
        api = load_api_config(path)
        return await _enroll_existing(state, path, api, terminal, network=network,
                                      method=method, factory=factory)
    except TelyxError as exc:
        if exc.details.get("retained_session"):
            exc.details["retained_api_file"] = str(path)
        raise
    finally:
        lease.close()


async def _enroll_existing(state, api_file, api, terminal, *, network, method, factory):
    if factory is None:
        factory = TestEnrollmentClient if network == "test" else EnrollmentClient
    phone=None
    if method=="qr":
        # Check the actual terminal before any native login-token export.
        terminal.require_login_qr()
        from .qr_enrollment import qr_login
    elif method=="phone":
        while True:
            phone=utils.parse_phone(terminal.secret("Existing Telegram user's international phone number",echo=True))
            if phone:
                break
            terminal.line("Enter a valid international phone number, including the country code.", "error")
    else:
        raise TelyxError("enrollment_method_unknown")
    directory = Path(tempfile.mkdtemp(prefix="enrolled-", dir=state))
    session = directory / "account.session"
    client = None
    lease = None
    submission_started = False
    keep_session = False
    verified = False
    try:
        # SQLite file is created only inside a new owner-only directory.
        session.touch(mode=0o600, exist_ok=False)
        lease = FileLease(session)
        client = factory(str(session), api.api_id, api.api_hash, request_retries=0,
                         flood_sleep_threshold=0, raise_last_call_error=True)
        if network == "test":
            # Only the newly created session is changed; never change an
            # adopted session's DC or carry an authorization key across networks.
            await utils.maybe_async(client.session.set_dc(*TEST_DC))
            await utils.maybe_async(client.session.save())
        await client.connect()
        await verify_network(client, network)
        if method=="phone":
            terminal.line(f"Requesting a login code for this {network.title()} Network account.", "muted")
        # Save the private locator before the first possibly effective
        # authentication request, including a lost SendCode/ExportLoginToken response.
        # A failed directory fsync can follow successful locator publication.
        # Never delete its session because the local write response was lost.
        keep_session = True
        try:
            Recovery(state).remember("enrollment", network=network, session=str(session), api_file=str(api_file))
        except (OSError,TelyxError) as exc:
            raise TelyxError("enrollment_recovery_unconfirmed",retained_session=str(session),
                             login_submitted=False,**exception_details(exc)) from None
        submission_started = True
        if method=="qr":
            try:
                acknowledged_user=await qr_login(client,terminal,network)
            except errors.SessionPasswordNeededError:
                acknowledged_user=await enter_password(client,terminal)
        else:
            acknowledged_user=await phone_login(client,terminal,phone)
        me = await client.get_me()
        if me is None or me.bot or type(me.id) is not int or me.id<=0:
            raise TelyxError("authorized_user_required")
        if isinstance(acknowledged_user,(types.User,types.UserEmpty)):
            if (not isinstance(acknowledged_user,types.User) or acknowledged_user.bot
                    or acknowledged_user.deleted or acknowledged_user.id!=me.id):
                raise TelyxError("enrollment_identity_mismatch")
        # Recheck the actual network after login as well.
        await verify_network(client, network)
        verified = True
        return str(session), me.id
    except EndInput:
        # Preserve menu termination; the durable locator survives a lost TTY.
        raise
    except (Back, KeyboardInterrupt, asyncio.CancelledError):
        if keep_session:
            raise TelyxError("enrollment_cancelled",retained_session=str(session),
                             login_submitted=submission_started) from None
        raise
    except TelyxError as exc:
        if submission_started:
            raise TelyxError(exc.details["kind"], **{k: v for k, v in exc.details.items() if k != "kind"},
                             retained_session=str(session)) from None
        raise
    except (errors.PhoneNumberUnoccupiedError, errors.PhoneCodeExpiredError,
            errors.AuthRestartError) as exc:
        kind = {errors.PhoneNumberUnoccupiedError: "enrollment_existing_account_required",
                errors.PhoneCodeExpiredError: "enrollment_code_expired",
                errors.AuthRestartError: "enrollment_restart_required"}[type(exc)]
        details = {k: v for k, v in provider_error(exc).items() if k != "kind"}
        if submission_started:
            details["retained_session"] = str(session)
        raise TelyxError(kind, **details) from None
    except Exception as exc:
        # Never render the provider exception's message (may include secrets).
        details = {k: v for k, v in provider_error(exc).items() if k != "kind"}
        if submission_started:
            details["retained_session"] = str(session)
        raise TelyxError("enrollment_unconfirmed" if submission_started else "enrollment_failed",
                         **details) from None
    finally:
        try:
            if client is not None:
                try:
                    await client.disconnect()
                except (Exception, asyncio.CancelledError, KeyboardInterrupt, EndInput) as exc:
                    # If disconnect fails, keep the session and its locator,
                    # even if cancellation arrived before authentication.
                    locator_error = None
                    if not keep_session:
                        # Retain the session even if the recovery directory
                        # cannot be written after an uncertain disconnect.
                        keep_session = True
                        try:
                            Recovery(state).remember("enrollment", network=network, session=str(session), api_file=str(api_file))
                        except (OSError, TelyxError) as locator:
                            locator_error = (locator.details if isinstance(locator, TelyxError)
                                             else {"kind": "recovery_locator_write_failed"})
                    if isinstance(exc, EndInput):
                        raise
                    raise TelyxError("session_close_failed", stage="native_disconnect",
                                     **{k: v for k, v in provider_error(exc).items() if k != "kind"},
                                     retained_session=str(session),
                                     **({"locator_error": locator_error} if locator_error else {})) from None
        finally:
            if lease is not None:
                lease.close()
            if not verified and not keep_session:
                shutil.rmtree(directory)
