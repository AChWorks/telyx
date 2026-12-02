# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Operator-entered Main Network user login, never invoked by API/MCP."""
import asyncio
from pathlib import Path
import shutil
import tempfile

from telethon import TelegramClient, errors, functions, utils

from .config import TelyxError, load_api_config
from .telegram import provider_error
from .terminal import Back, EndInput
from .recovery import Recovery


class EnrollmentClient(TelegramClient):
    """Continue only an explicit DC redirect handled by native Telethon.

    With request_retries=0 Telethon switches DC and raises the original
    migration error at the end of its request loop. Reissue that exact
    rejected request only after a completed native switch. Other failures
    (including an ambiguous server/transport outcome) are not retried.
    """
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


async def enroll_main(state, api_file, terminal, *, factory=EnrollmentClient):
    """Create a unique session, verify identity, and return its local path.

    No automatic registration, code submission by an agent, resend or
    network fallback. A possibly authorized session is retained for
    explicit reconciliation instead of blindly creating another login.
    """
    api = load_api_config(Path(api_file))
    while True:
        phone = utils.parse_phone(terminal.secret("Existing Telegram user's international phone number", echo=True))
        if phone:
            break
        terminal.line("Enter a valid international phone number, including the country code.", "error")
    directory = Path(tempfile.mkdtemp(prefix="enrolled-", dir=state))
    session = directory / "account.session"
    client = None
    submission_started = False
    verified = False
    try:
        # SQLite file is created only inside a new owner-only directory.
        session.touch(mode=0o600, exist_ok=False)
        client = factory(str(session), api.api_id, api.api_hash, request_retries=0,
                         flood_sleep_threshold=0, raise_last_call_error=True)
        await client.connect()
        config = await client(functions.help.GetConfigRequest())
        if config.test_mode:
            raise TelyxError("network_mismatch")
        terminal.line("Requesting a login code for this Main Network account.", "muted")
        # Save the private locator before the first possibly effective
        # authentication request, including a lost response to SendCode.
        Recovery(state).remember("enrollment", network="main", session=str(session))
        submission_started = True
        sent = await client.send_code_request(phone)
        while True:
            code = terminal.secret("Telegram login code", echo=True)
            try:
                await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
                break
            except errors.PhoneCodeInvalidError:
                terminal.line("The code was rejected. Enter the correct code; no new code was requested.", "error")
            except errors.SessionPasswordNeededError:
                while True:
                    password = terminal.secret("Telegram two-step verification password")
                    try:
                        await client.sign_in(password=password)
                        break
                    except errors.PasswordHashInvalidError:
                        terminal.line("The password was rejected. Try again or cancel.", "error")
                break
        me = await client.get_me()
        if me is None or me.bot:
            raise TelyxError("authorized_user_required")
        # Recheck the actual network after login as well.
        if (await client(functions.help.GetConfigRequest())).test_mode:
            raise TelyxError("network_mismatch")
        verified = True
        return str(session), me.id
    except EndInput:
        # Preserve menu termination; the durable locator survives a lost TTY.
        raise
    except (Back, KeyboardInterrupt, asyncio.CancelledError):
        if submission_started:
            raise TelyxError("enrollment_cancelled", retained_session=str(session)) from None
        raise
    except TelyxError as exc:
        if submission_started:
            raise TelyxError(exc.details["kind"], **{k: v for k, v in exc.details.items() if k != "kind"},
                             retained_session=str(session)) from None
        raise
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
                    if not submission_started:
                        Recovery(state).remember("enrollment", network="main", session=str(session))
                        submission_started = True
                    if isinstance(exc, EndInput):
                        raise
                    raise TelyxError("session_close_failed", stage="native_disconnect",
                                     **{k: v for k, v in provider_error(exc).items() if k != "kind"},
                                     retained_session=str(session)) from None
        finally:
            if not verified and not submission_started:
                shutil.rmtree(directory)
