# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Operator-entered Main Network user login, never invoked by API/MCP."""
from pathlib import Path
import shutil
import tempfile

from telethon import TelegramClient, errors, functions, utils

from .config import APIConfig, TelyxError, read_private_json
from .terminal import Back, EndInput


async def enroll_main(state, api_file, terminal, *, factory=TelegramClient):
    """Create a unique session, verify identity, and return its local path.

    No automatic registration, code submission by an agent, resend or
    network fallback. A possibly authorized session is retained for
    explicit reconciliation instead of blindly creating another login.
    """
    api = APIConfig.model_validate(read_private_json(Path(api_file)))
    while True:
        phone = utils.parse_phone(terminal.secret("Existing Telegram user's international phone number"))
        if phone:
            break
        terminal.line("Enter a valid international phone number, including the country code.", "error")
    directory = Path(tempfile.mkdtemp(prefix="enrolled-", dir=state))
    session = directory / "account.session"
    client = None
    sign_in_attempted = False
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
        sent = await client.send_code_request(phone)
        while True:
            code = terminal.secret("Telegram login code")
            sign_in_attempted = True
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
    except (Back, EndInput, KeyboardInterrupt):
        if sign_in_attempted:
            raise TelyxError("enrollment_cancelled", retained_session=str(session)) from None
        raise
    except TelyxError as exc:
        if sign_in_attempted:
            raise TelyxError(exc.details["kind"], **{k: v for k, v in exc.details.items() if k != "kind"},
                             retained_session=str(session)) from None
        raise
    except Exception as exc:
        # Never render the provider exception's message (may include secrets).
        details = {"provider_error": type(exc).__name__}
        if isinstance(getattr(exc, "seconds", None), int):
            details["retry_after"] = exc.seconds
        if sign_in_attempted:
            details["retained_session"] = str(session)
        raise TelyxError("enrollment_unconfirmed" if sign_in_attempted else "enrollment_failed",
                         **details) from None
    finally:
        try:
            if client is not None:
                try:
                    await client.disconnect()
                except Exception as exc:
                    # If disconnect fails, keep the session for the operator.
                    sign_in_attempted = True
                    raise TelyxError("session_close_failed", provider_error=type(exc).__name__,
                                     retained_session=str(session)) from None
        finally:
            if not verified and not sign_in_attempted:
                shutil.rmtree(directory)
