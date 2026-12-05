# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Explicit private phonebook effects; no phone discovery or implicit sync."""
import asyncio
import hashlib
import json
import struct
from datetime import datetime

from telethon import errors, functions, types, utils
from telethon.tl.core.messagecontainer import MessageContainer
from telethon.tl.core.tlmessage import TLMessage

from .artifacts import ArtifactRef
from .config import TelyxError
from .diagnostic import exception_details, native_readback_error
from .message_content import native_entities
from .values import digest, encode

EXPORT = "operator_contacts_export"
ABORT = "operator_contacts_export_abort"
IMPORT = "operator_contacts_import"
REMOVE = "operator_contacts_remove_by_phone"
FORMAT = "telyx.phonebook.v1"


def import_projection(response, count):
    """Correlate native client IDs, not phone numbers or returned User objects."""
    if not isinstance(response, types.contacts.ImportedContacts):
        raise TelyxError("phonebook_import_acknowledgement_unconfirmed")
    if not isinstance(response.imported, list) or not isinstance(response.retry_contacts, list):
        raise TelyxError("phonebook_import_correlation_unconfirmed")
    mapped, retry = {}, set()
    for row in response.imported:
        if (not isinstance(row, types.ImportedContact)
                or type(row.client_id) is not int or not 0 <= row.client_id < count
                or row.client_id in mapped or type(row.user_id) is not int or row.user_id <= 0):
            raise TelyxError("phonebook_import_correlation_unconfirmed")
        mapped[row.client_id] = row.user_id
    for index in response.retry_contacts:
        if type(index) is not int or not 0 <= index < count or index in retry or index in mapped:
            raise TelyxError("phonebook_import_correlation_unconfirmed")
        retry.add(index)
    rows = []
    for index in range(count):
        if index in mapped:
            row = {"index": index, "status": "mapped", "marked_id": mapped[index]}
        elif index in retry:
            row = {"index": index, "status": "retry_required"}
        else:
            row = {"index": index, "status": "unresolved"}
        rows.append(row)
    return {"provider_acknowledged": True, "readback_verified": False,
            "complete": len(mapped) == count, "entries": rows,
            "entry_count": count, "basis": "native_import_acknowledgement"}


def saved_document(response):
    if not isinstance(response, list):
        raise TelyxError("phonebook_saved_inventory_unconfirmed")
    rows = []
    for row in response:
        if (not isinstance(row, types.SavedPhoneContact)
                or any(not isinstance(v, str) for v in (row.phone, row.first_name, row.last_name))
                or (row.date is not None and not isinstance(row.date, datetime))):
            raise TelyxError("phonebook_saved_inventory_unconfirmed")
        rows.append({"phone": row.phone, "first_name": row.first_name, "last_name": row.last_name,
                     "date": row.date.isoformat() if row.date is not None else None})
    return {"format": FORMAT, "contacts": rows}


def read_export(store, ref):
    with store.open_verified(ref) as stream:
        value = json.load(stream)
    if (not isinstance(value, dict) or set(value) != {"format", "contacts"}
            or value["format"] != FORMAT or not isinstance(value["contacts"], list)):
        raise TelyxError("phonebook_export_format_unconfirmed")
    for row in value["contacts"]:
        if (not isinstance(row, dict) or set(row) != {"phone", "first_name", "last_name", "date"}
                or any(not isinstance(row[k], str) for k in ("phone", "first_name", "last_name"))
                or (row["date"] is not None and not isinstance(row["date"], str))):
            raise TelyxError("phonebook_export_format_unconfirmed")
    return {"artifact": ref.model_dump(), **value}


class Takeout:
    """Own only an exact contacts-only takeout on the existing SDK session."""

    def __init__(self, client, export_id, guard, current_key, progress):
        self.client = client
        self.session = client.session
        self.sender = client._sender
        self.dc = self.session.dc_id
        self.export_id = export_id
        self.check = guard
        self.current_key = current_key
        self.key = current_key()
        self.progress = progress
        self.id = None
        self.ref = None
        self.evidence = {}
        self.finish_started = False

    def guard(self):
        self.check()
        if (self.client.session is not self.session or self.current_key() != self.key
                or self.session.dc_id != self.dc or self.client._sender is not self.sender
                or getattr(getattr(self.sender, "_connection", None), "_dc_id", None) != self.dc):
            raise TelyxError("phonebook_takeout_context_changed")

    async def call(self, request, *, active=False):
        verify = self.active if active else self.guard
        verify()
        await request.resolve(self.client, utils)
        verify()
        # Generic TelegramClient._call can migrate the primary session even
        # with zero retries. A takeout and its ID belong to the selected
        # existing authorization/connection, never another sender.
        try:
            result = await self.sender.send(request)
        except Exception:
            verify()
            raise
        verify()
        return result

    def active(self):
        self.guard()
        if self.id is None or self.session.takeout_id != self.id:
            raise TelyxError("phonebook_takeout_context_changed")

    def reference(self, value):
        return digest(["private_phonebook_takeout", self.key, self.export_id, value])

    def record(self, stage):
        self.progress({"stage": stage, "session_ref": self.key,
                       **({"takeout_ref": self.ref} if self.ref is not None else {}),
                       **self.evidence})

    def require_idle(self):
        self.guard()
        if self.session.takeout_id is not None:
            raise TelyxError("phonebook_takeout_already_active")

    async def start(self):
        self.require_idle()
        self.record("takeout_init_submitted")
        response = await self.call(functions.account.InitTakeoutSessionRequest(contacts=True))
        self.guard()
        if (not isinstance(response, types.account.Takeout) or type(response.id) is not int
                or not -(2**63) <= response.id < 2**63):
            raise TelyxError("phonebook_takeout_identity_unconfirmed")
        # An unrelated takeout appearing during the request is not ours.
        if self.session.takeout_id is not None:
            raise TelyxError("phonebook_takeout_context_changed")
        self.id, self.ref = response.id, self.reference(response.id)
        # Keep the native ID in the SDK session, never in the journal.
        # Persist its opaque ownership reference before attempting the SDK
        # setter/commit (the setter itself performs SQLite writes). Even if
        # the journal write fails, retain the received ID for safe cleanup.
        try:
            self.record("takeout_active")
        finally:
            self.session.takeout_id = self.id
            self.session.save()
        self.active()

    async def read(self):
        self.active()
        result = await self.call(functions.InvokeWithTakeoutRequest(
            self.id, functions.contacts.GetSavedRequest()), active=True)
        self.active()
        return saved_document(result)

    def clear(self):
        self.active()
        self.session.takeout_id = None
        self.session.save()

    async def finish(self, success, *, recovery=False):
        self.active()
        self.record("takeout_finish_submitted" if success else "takeout_abort_submitted")
        self.active()
        self.finish_started = True
        try:
            result = await self.call(functions.InvokeWithTakeoutRequest(
                self.id, functions.account.FinishTakeoutSessionRequest(success=True if success else None)), active=True)
        except errors.TakeoutInvalidError:
            if not recovery:
                raise
            # This is evidence of an invalid exact ID, not of a successful
            # earlier export or acknowledgement of a previous finish.
            self.active()
            # The owning export must retain durable terminal evidence before
            # the exact SDK ID is retired. A failed write leaves it recoverable.
            self.record("takeout_invalid")
            self.clear()
            return "provider_takeout_invalid"
        self.active()
        if result is not True:
            raise TelyxError("phonebook_takeout_finish_unconfirmed")
        # Never retire the only recoverable native ID in a finally block:
        # progress is a durable write, which can fail after native success.
        self.record("takeout_finished" if success else "takeout_aborted")
        self.clear()
        return "provider_acknowledged"

    def adopt(self, previous):
        self.guard()
        progress = previous.get("progress") or {}
        if ((previous.get("intent") or {}).get("action") != EXPORT
                or previous.get("outcome") != "outcome_unknown"):
            raise TelyxError("phonebook_export_not_recoverable")
        ref = progress.get("takeout_ref")
        if not isinstance(ref, str) or progress.get("session_ref") != self.key:
            raise TelyxError("phonebook_takeout_ownership_unconfirmed")
        self.ref = ref
        self.evidence = {k: progress[k] for k in ("artifact", "entry_count") if k in progress}
        self.id = self.session.takeout_id
        terminal = progress.get("stage") in ("takeout_finished", "takeout_aborted", "takeout_invalid")
        if self.id is None:
            if terminal:
                self.session.save()
                return "already_cleared_after_native_evidence"
            raise TelyxError("phonebook_takeout_ownership_unconfirmed")
        if type(self.id) is not int or self.reference(self.id) != ref:
            raise TelyxError("phonebook_takeout_ownership_unconfirmed")
        if terminal:
            self.clear()
            return "cleared_after_native_evidence"
        return None


async def export_phonebook(takeout, publish):
    try:
        await takeout.start()
        doc = await takeout.read()
        content = encode(doc).encode("utf-8")
        ref = ArtifactRef(sha256=hashlib.sha256(content).hexdigest(), size=len(content))
        takeout.evidence = {"artifact": ref.model_dump(), "entry_count": len(doc["contacts"])}
        takeout.record("takeout_data_ready")
        await publish(ref, content)
        takeout.active()
        takeout.record("takeout_artifact_sealed")
        await takeout.finish(True)
    except (Exception, asyncio.CancelledError) as exc:
        # Before obtaining an ID the original provider rejection (including
        # TAKEOUT_INIT_DELAY) is meaningful. No ID means no abort authority.
        if takeout.id is None:
            raise
        cleanup = None
        # Never send a second finish after an uncertain finish submission.
        # A failure before finish can abort only the exact known active ID.
        if not takeout.finish_started:
            try:
                await takeout.finish(False)
            except (Exception, asyncio.CancelledError) as error:
                cleanup = native_readback_error("phonebook_takeout_abort_unconfirmed", error).details
        if isinstance(exc, asyncio.CancelledError):
            raise
        failure = native_readback_error("phonebook_export_unconfirmed", exc)
        if cleanup is not None:
            failure.details["cleanup_error"] = cleanup
        raise failure from None
    return {"artifact": ref.model_dump(), "entry_count": len(doc["contacts"]),
            "format": FORMAT, "complete": True, "takeout_finished": True,
            "basis": "native_saved_phonebook"}


def validated_private_request(client, request):
    # Serialize the exact request as it will reach RequestState, before
    # reservation. The SDK sender logs the entire request on struct.error.
    # The owned client's receive-updates setting is stable for its lifetime;
    # account_context guards the same client at submission. Account for the
    # wrapper that TelegramClient._call adds when updates are disabled.
    effective = functions.InvokeWithoutUpdatesRequest(request) if client._no_updates else request
    try:
        size = len(bytes(effective))
    except (struct.error, TypeError, ValueError, OverflowError) as exc:
        raise TelyxError("phonebook_request_not_serializable",
                         **exception_details(exc)) from None
    # Match the installed SDK MessagePacker's individual-request test.
    # It checks uncompressed RequestState.data before message construction
    # and gzip. Do not impose a contact quota or guess a per-entry limit.
    maximum = MessageContainer.MAXIMUM_SIZE - TLMessage.SIZE_OVERHEAD
    if size > maximum:
        raise TelyxError("phonebook_request_too_large",
                         serialized_bytes=size, max_serialized_bytes=maximum)
    # Retain no serialized payload; submit the same native request object
    # through the normal client path, which applies any wrapper itself.
    return request


async def prepare_phonebook(client, method, req, check, authorize, *, current_key,
                            progress, publish, previous, parent_progress):
    """Prepare an exact effect; Core reserves and serializes its operation."""
    def guard():
        check()
        authorize(None)

    guard()
    if method == IMPORT:
        contacts = [types.InputPhoneContact(index, row.phone, row.first_name, row.last_name,
                    note=(types.TextWithEntities(row.note.text, native_entities(row.note.entities) or [])
                          if row.note is not None else None))
                    for index, row in enumerate(req.contacts)]
        request = validated_private_request(client, functions.contacts.ImportContactsRequest(contacts))

        async def invoke():
            guard()
            progress({"stage": "phonebook_import_submitted"})
            guard()
            response = await client(request)
            guard()
            return import_projection(response, len(contacts))
        return invoke, {"action": method, "entry_count": len(contacts)}
    if method == REMOVE:
        request = validated_private_request(client, functions.contacts.DeleteByPhonesRequest(req.phones))

        async def invoke():
            guard()
            progress({"stage": "phonebook_removal_submitted"})
            guard()
            response = await client(request)
            guard()
            if response is not True:
                raise TelyxError("phonebook_removal_acknowledgement_unconfirmed")
            return {"entry_count": len(req.phones), "provider_acknowledged": True,
                    "readback_verified": False, "basis": "native_removal_acknowledgement"}
        return invoke, {"action": method, "entry_count": len(req.phones)}
    if method == EXPORT:
        takeout = Takeout(client, req.operation_id, guard, current_key, progress)
        takeout.require_idle()

        async def invoke():
            return await export_phonebook(takeout, publish)
        return invoke, {"action": method}
    if method == ABORT:
        def record(value):
            # The owning export is the recovery authority. Persist its
            # progress first, then the current attempt; if either write
            # fails, finish() retains the ID. A subsequent recovery can
            # use the parent's terminal evidence without another RPC.
            parent_progress(value)
            progress(value)

        async def invoke():
            takeout = Takeout(client, req.export_operation_id, guard, current_key, record)
            result = takeout.adopt(previous())
            if result is None:
                try:
                    result = await takeout.finish(False, recovery=True)
                except Exception as exc:
                    raise native_readback_error("phonebook_takeout_recovery_unconfirmed", exc) from None
            return {"export_operation_id": req.export_operation_id,
                    "local_takeout_cleared": True, "basis": result}
        return invoke, {"action": method, "export_operation_id": req.export_operation_id}
    raise TelyxError("unknown_phonebook_action")
