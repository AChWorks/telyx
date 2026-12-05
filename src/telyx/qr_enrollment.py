# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Private operator QR enrollment using Telegram's native login-token flow.

No API/MCP operation, token export, image file, browser service or credential
transfer. A token is rendered locally and only its native expiry or a native
UpdateLoginToken can advance the export loop.
"""
import asyncio
import base64
from datetime import datetime,timezone

import qrcode
from telethon import events,functions,types

from .config import TelyxError


def login_matrix(token):
    # The provider supplies the token. The dependency is a local, pure Python
    # encoder; get_matrix does not require image-rendering dependencies.
    if not isinstance(token,bytes) or not token:
        raise TelyxError("enrollment_qr_token_unavailable")
    url="tg://login?token="+base64.urlsafe_b64encode(token).decode("ascii").rstrip("=")
    qr=qrcode.QRCode(border=4,error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(url)
    qr.make(fit=True)
    return qr.get_matrix()


async def qr_login(client,terminal,network):
    """Return the acknowledged user; shared enrollment verifies readback.

    Subscribe before the first export so an early acceptance isn't lost.
    Unlike QRLogin.wait(), which assumes the initial response is a token and
    installs its handler after export, explicitly handle every documented
    native response. Reuse Telethon's own DC and post-login handling.
    """
    accepted=asyncio.Event()

    async def handle(_update):
        accepted.set()

    client.add_event_handler(handle,events.Raw(types.UpdateLoginToken))
    request=functions.auth.ExportLoginTokenRequest(client.api_id,client.api_hash,[])
    try:
        while True:
            # Clear before the RPC, not after receiving its response. A
            # notification arriving during the RPC remains observable.
            accepted.clear()
            native=await client(request)
            if isinstance(native,types.auth.LoginTokenMigrateTo):
                if (type(native.dc_id) is not int or native.dc_id<=0
                        or not isinstance(native.token,bytes) or not native.token):
                    raise TelyxError("enrollment_qr_migration_unconfirmed")
                # EnrollmentClient._switch_dc verifies the selected network
                # before any ImportLoginToken can be sent.
                await client._switch_dc(native.dc_id)
                native=await client(functions.auth.ImportLoginTokenRequest(native.token))
                if not isinstance(native,types.auth.LoginTokenSuccess):
                    raise TelyxError("enrollment_qr_migration_unconfirmed")
            if isinstance(native,types.auth.LoginTokenSuccess):
                authorization=native.authorization
                if isinstance(authorization,types.auth.AuthorizationSignUpRequired):
                    raise TelyxError("enrollment_existing_account_required")
                if not isinstance(authorization,types.auth.Authorization):
                    raise TelyxError("enrollment_authorization_unconfirmed")
                user=authorization.user
                if (not isinstance(user,types.User) or user.bot or user.deleted
                        or type(user.id) is not int or user.id<=0):
                    raise TelyxError("authorized_user_required")
                # Same Telethon post-login hook used by its QRLogin.wait().
                await client._on_login(user)
                return user
            if not isinstance(native,types.auth.LoginToken):
                raise TelyxError("enrollment_qr_token_unavailable")
            if accepted.is_set():
                # Provider accepted during export: resolve the actual state,
                # never display a token already signalled as accepted.
                continue
            expires=native.expires
            if not isinstance(expires,datetime) or expires.tzinfo is None:
                raise TelyxError("enrollment_qr_expiry_unavailable")
            seconds=(expires-datetime.now(timezone.utc)).total_seconds()
            if seconds<=0:
                # An already-expired response is not a valid new QR; don't
                # spin on a provider repeatedly returning stale tokens.
                raise TelyxError("enrollment_qr_expired_response")
            deadline=asyncio.get_running_loop().time()+seconds
            matrix=login_matrix(native.token)
            # Returns only on provider acceptance or actual token expiry.
            # Cancellation/EOF and unexpected failures propagate, retaining
            # the exact private session. No transport-error retries.
            await terminal.wait_login_qr(matrix,network,accepted,deadline)
    finally:
        client.remove_event_handler(handle)
