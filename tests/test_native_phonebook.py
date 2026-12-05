# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Private native phonebook contracts; all provider data here is synthetic."""
import asyncio
import copy
import json
import logging
import sys
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError
from telethon import errors, functions, types
from telethon.sessions import MemorySession, SQLiteSession

from fixture_peers import ContextFixture, NativeContextSession, HUMAN
from telyx.config import AccountAccess, TelyxError
from telyx.core import Core
from telyx.models import CORE_METHODS, PRIVATE_PHONEBOOK_METHODS, PRIVATE_PHONEBOOK_MUTATIONS
from telyx.native_phonebook import IMPORT, REMOVE, EXPORT, ABORT, FORMAT, Takeout
from telyx.surface import PUBLIC_METHODS

ACCOUNT = {"network": "main", "account": "alice"}
PHONE = "+12025550100"  # reserved fictional 555-01xx range
PHONE2 = "+12025550101"
PHONE3 = "+12025550102"
NATIVE_ID = -9223372036854775543
NAME = "Synthetic Private Phonebook Name"
NOTE = "Synthetic Private Contact Note"
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)
READ = "operator_contacts_export_read"
DELETE = "operator_contacts_export_delete"
CONTACTS = [
    {"phone": PHONE, "first_name": NAME, "last_name": "Example",
     "note": {"text": NOTE, "entities": [{"kind": "MessageEntityBold", "offset": 0, "length": 9}]}},
    {"phone": PHONE2, "first_name": "Retry"},
    {"phone": PHONE3, "first_name": "Unresolved"},
]


class PhonebookTests(ContextFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.core.accounts["alice"].ai_access = AccountAccess(mode="full_management")
        self.configure()

    def configure(self, mode=None, *, active=None, key=123456789):
        self.mode = mode
        self.calls = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.sdk = SimpleNamespace(dc_id=2, takeout_id=active,
                                   auth_key=SimpleNamespace(key_id=key), save=Mock())
        self.client.session = self.sdk
        self.client._no_updates = False
        self.sender = SimpleNamespace(_connection=SimpleNamespace(_dc_id=2), send=AsyncMock())
        self.client._sender = self.sender
        self.client.side_effect = self.native
        self.sender.send.side_effect = self.native

    async def native(self, req):
        self.calls.append(req)
        bytes(req)
        if isinstance(req, functions.contacts.ImportContactsRequest):
            self.assertEqual([row.client_id for row in req.contacts], list(range(len(req.contacts))))
            self.assertEqual(req.contacts[0].phone, PHONE)
            if len(req.contacts) > 1:
                self.assertEqual(req.contacts[0].note.text, NOTE)
                self.assertIsInstance(req.contacts[0].note.entities[0], types.MessageEntityBold)
            if self.mode == "import_lost":
                raise ConnectionError()
            if self.mode == "import_rejected":
                raise errors.PhoneNumberInvalidError(req)
            imported = [types.ImportedContact(HUMAN.id, 0)]
            retry = [1] if len(req.contacts) > 1 else []
            if self.mode == "import_duplicate":
                imported.append(types.ImportedContact(HUMAN.id, 0))
            elif self.mode == "import_conflict":
                retry.append(0)
            elif self.mode == "import_unknown_index":
                imported = [types.ImportedContact(HUMAN.id, len(req.contacts))]
            elif self.mode == "import_invalid_id":
                imported = [types.ImportedContact(0, 0)]
            # The returned native User vector must never be copied.
            user = copy.deepcopy(HUMAN)
            user.phone = PHONE
            return types.contacts.ImportedContacts(imported, [], retry, [user])
        if isinstance(req, functions.contacts.DeleteByPhonesRequest):
            self.assertEqual(req.phones, [PHONE, PHONE2])
            if self.mode == "remove_lost":
                raise ConnectionError()
            return self.mode != "remove_false"
        if isinstance(req, functions.account.InitTakeoutSessionRequest):
            self.assertTrue(req.contacts)
            for flag in ("message_users", "message_chats", "message_megagroups", "message_channels", "files", "file_max_size"):
                self.assertIsNone(getattr(req, flag))
            if self.mode == "init_delay":
                raise errors.TakeoutInitDelayError(req, capture=600)
            if self.mode == "init_lost":
                raise ConnectionError()
            return types.account.Takeout(NATIVE_ID)
        if isinstance(req, functions.InvokeWithTakeoutRequest):
            self.assertEqual(req.takeout_id, NATIVE_ID)
            if isinstance(req.query, functions.contacts.GetSavedRequest):
                if self.mode == "read_lost":
                    raise ConnectionError()
                if self.mode == "read_bad_shape":
                    return [types.UserEmpty(HUMAN.id)]
                if self.mode == "read_migrate":
                    raise errors.UserMigrateError(req, capture=4)
                if self.mode == "read_changed_dc":
                    self.sender._connection._dc_id = 4
                if self.mode == "read_blocked":
                    self.entered.set()
                    await self.release.wait()
                return [types.SavedPhoneContact(PHONE, NAME, "Example", NOW),
                        types.SavedPhoneContact(PHONE2, "", "", None)]
            if isinstance(req.query, functions.account.FinishTakeoutSessionRequest):
                if self.mode == "finish_lost":
                    raise ConnectionError()
                if self.mode == "finish_false":
                    return False
                if self.mode == "finish_invalid":
                    raise errors.TakeoutInvalidError(req)
                return True
        raise AssertionError(type(req))

    async def call(self, method, *, operator=True, **args):
        return await self.core.dispatch(method, {**ACCOUNT, **args},
                                        trusted_caller="operator" if operator else "delegated")

    async def exported(self, op="export"):
        r = await self.call(EXPORT, operation_id=op)
        self.assertTrue(r["ok"], r)
        return r["result"]["artifact"], r

    def no_private_data(self, value):
        raw = json.dumps(value, ensure_ascii=False)
        for item in (PHONE, PHONE2, PHONE3, NAME, NOTE, str(NATIVE_ID)):
            self.assertNotIn(item, raw)

    async def test_import_correlation_partial_and_exact_replay(self):
        args = {"operation_id": "import", "contacts": CONTACTS}
        r = await self.call(IMPORT, **args)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["outcome"], "confirmed")
        self.assertEqual(r["result"]["entries"], [
            {"index": 0, "status": "mapped", "marked_id": HUMAN.id},
            {"index": 1, "status": "retry_required"},
            {"index": 2, "status": "unresolved"}])
        self.assertFalse(r["result"]["complete"])
        self.assertFalse(r["result"]["readback_verified"])
        self.no_private_data(r)
        self.assertEqual(await self.call(IMPORT, **args), r)
        self.assertEqual(len(self.calls), 1)
        changed = copy.deepcopy(args)
        changed["contacts"][0]["first_name"] = "Changed"
        r = await self.call(IMPORT, **changed)
        self.assertEqual(r["error"]["kind"], "operation_identity_conflict")
        self.assertEqual(len(self.calls), 1)
        raw = self.core.journal.db.execute("SELECT fingerprint,intent,response FROM operations WHERE id='import'").fetchone()
        self.no_private_data(raw)

    async def test_import_invalid_native_correlation_is_unknown_not_retried(self):
        for mode in ("import_duplicate", "import_conflict", "import_unknown_index", "import_invalid_id",
                     "import_lost", "import_rejected"):
            with self.subTest(mode=mode):
                self.configure(mode)
                args = {"operation_id": mode, "contacts": CONTACTS}
                r = await self.call(IMPORT, **args)
                self.assertFalse(r["ok"], r)
                self.assertEqual(r["outcome"], "provider_rejected" if mode == "import_rejected" else "outcome_unknown")
                self.no_private_data(r)
                self.assertEqual(await self.call(IMPORT, **args), r)
                self.assertEqual(len(self.calls), 1)

    async def test_selected_removal_native_acknowledgement_is_not_readback(self):
        args = {"operation_id": "delete", "phones": [PHONE[1:], PHONE2]}
        r = await self.call(REMOVE, **args)
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["result"]["provider_acknowledged"])
        self.assertFalse(r["result"]["readback_verified"])
        self.assertEqual(r["result"]["entry_count"], 2)
        self.assertEqual(await self.call(REMOVE, **args), r)
        self.assertEqual(len(self.calls), 1)
        self.no_private_data(r)
        for mode in ("remove_false", "remove_lost"):
            self.configure(mode)
            args["operation_id"] = mode
            r = await self.call(REMOVE, **args)
            self.assertEqual(r["outcome"], "outcome_unknown")
            self.assertEqual(await self.call(REMOVE, **args), r)
            self.assertEqual(len(self.calls), 1)

    async def test_private_scope_does_not_expand_existing_delegated_grants(self):
        for mode in ("full_management", "read_only", "custom_access"):
            fields = {"methods": ["contacts_list", "account_operation", "account_operation_list"]} if mode == "custom_access" else {}
            self.core.accounts["alice"].ai_access = AccountAccess(mode=mode, **fields)
            for method in PRIVATE_PHONEBOOK_METHODS:
                r = await self.call(method, operator=False)
                self.assertEqual(r["error"]["kind"], "operator_required", (method,r))
        self.assertFalse(self.calls)
        self.core.accounts["alice"].ai_access = AccountAccess(mode="full_management")
        r = await self.call(IMPORT, operation_id="private-op", contacts=CONTACTS)
        self.assertTrue(r["ok"], r)
        self.assertEqual((await self.call("account_operation", operator=False, operation_id="private-op"))["error"]["kind"], "operator_required")
        visible = await self.call("account_operation_list", operator=False)
        self.assertEqual(visible["result"]["operations"], [])
        visible = await self.call("account_operation_list")
        self.assertEqual([v["operation_id"] for v in visible["result"]["operations"]], ["private-op"])

    async def seed_history(self, rows):
        from telyx.values import encode, digest
        await self.session.connect()
        scope = encode(["main", "alice", None])
        for op, action, outcome, stamp, extra in rows:
            self.core.journal.begin(op, scope, digest([op]), {"action": action, **extra},
                                    account_only=True)
            self.core.journal.finish(op, {"ok": outcome == "confirmed",
                                          "outcome": outcome, "operation_id": op})
            with self.core.journal.db:
                self.core.journal.db.execute("UPDATE operations SET updated_at=? WHERE id=?",
                                             (stamp, op))

    async def test_private_rows_do_not_affect_delegated_filters_or_pagination(self):
        rows = [
            ("ordinary-a", "account_profile_update", "confirmed", "2026-01-01T00:00:00Z", {}),
            ("ordinary-b", "contact_note_set", "outcome_unknown", "2026-01-03T00:00:00Z",
             {"affected_peer_ids": [HUMAN.id]}),
            ("ordinary-c", "account_profile_update", "provider_rejected", "2026-01-05T00:00:00Z", {}),
            ("legacy", None, "outcome_unknown", "2026-01-07T00:00:00Z", {}),
        ]
        await self.seed_history(rows)
        # Null historical intents must not disappear due to SQL's NOT IN.
        with self.core.journal.db:
            self.core.journal.db.execute("UPDATE operations SET intent=NULL WHERE id='legacy'")
        queries = [{}, {"limit": 1}, {"limit": 1, "offset": 1}, {"limit": 1, "offset": 2},
                   {"limit": 2, "offset": 2}, {"limit": 1, "offset": 4},
                   {"outcome": "confirmed"}, {"outcome": "outcome_unknown"},
                   {"updated_before": "2026-01-04T00:00:00Z"},
                   {"action": "account_profile_update"}, {"action": "contact_note_set"},
                   {"action": IMPORT, "outcome": "confirmed", "limit": 1},
                   {"action": EXPORT, "updated_before": "2026-01-04T00:00:00Z", "limit": 1},
                   {"action": ABORT, "outcome": "outcome_unknown", "limit": 1},
                   {"action": "operator_session_logout", "limit": 1}]
        grants = [AccountAccess(mode="full_management"), AccountAccess(mode="read_only"),
                  AccountAccess(mode="custom_access", methods=["account_operation_list"],
                                peer_ids=[101])]
        baseline = []
        for grant in grants:
            self.core.accounts["alice"].ai_access = grant
            baseline.append([await self.call("account_operation_list", operator=False, **q) for q in queries])
        self.assertTrue(all(result["ok"] for group in baseline for result in group))
        self.assertEqual(baseline[-1][0]["result"]["skipped_unavailable"], 1)
        private_rows = [
            ("private-a", IMPORT, "confirmed", "2026-01-02T00:00:00Z", {}),
            ("private-b", EXPORT, "outcome_unknown", "2026-01-02T12:00:00Z", {}),
            ("private-c", REMOVE, "provider_rejected", "2026-01-04T00:00:00Z", {}),
            ("private-d", ABORT, "outcome_unknown", "2026-01-06T00:00:00Z", {}),
            ("private-e", "operator_session_logout", "confirmed", "2026-01-06T12:00:00Z", {}),
        ]
        await self.seed_history(private_rows)
        for grant, expected in zip(grants, baseline):
            self.core.accounts["alice"].ai_access = grant
            actual = [await self.call("account_operation_list", operator=False, **q) for q in queries]
            self.assertEqual(actual, expected, grant.mode)
        owner = await self.call("account_operation_list")
        self.assertEqual({r["operation_id"] for r in owner["result"]["operations"]},
                         {r[0] for r in rows + private_rows})
        for op, action, outcome, stamp, _ in private_rows:
            owner = await self.call("account_operation_list", action=action, outcome=outcome, limit=1)
            self.assertEqual([r["operation_id"] for r in owner["result"]["operations"]], [op])
            self.assertEqual(owner["result"]["next_offset"], 1)

    async def test_validation_before_provider_and_without_raw_input(self):
        cases = [
            (IMPORT, {"contacts": []}),
            (IMPORT, {"contacts": [CONTACTS[0], {**CONTACTS[0], "phone": PHONE[1:]}]}),
            (IMPORT, {"contacts": [{**CONTACTS[0], "phone": "private-invalid-" + PHONE}]}),
            (IMPORT, {"contacts": [{**CONTACTS[0], "note": {"text": "X", "entities": [
                {"kind": "MessageEntityBold", "offset": 0, "length": 9}]}}]}),
            (REMOVE, {"phones": [PHONE, PHONE[1:]]}),
            (REMOVE, {"phones": [True]}),
            (ABORT, {"export_operation_id": "invalid"}),
            (EXPORT, {"message_users": True}),
        ]
        for method, payload in cases:
            r = await self.call(method, operation_id="invalid", **payload)
            self.assertEqual(r["error"]["kind"], "invalid_request", r)
            self.no_private_data(r)
        r = await self.core.dispatch(EXPORT, {"network": "test", "account": "alice", "operation_id": "wrong"},
                                     trusted_caller="operator")
        self.assertEqual(r["error"]["kind"], "account_network_mismatch")
        self.assertFalse(self.calls)

    async def test_unrepresentable_emoji_note_rejected_at_shared_input_boundary(self):
        contacts = copy.deepcopy(CONTACTS)
        contacts[1]["note"] = {"text": NOTE, "entities": [
            {"kind": "MessageEntityCustomEmoji", "offset": 0, "length": 1,
             "document_id": 2**63}]}
        with self.assertNoLogs(level="WARNING"):
            result = await self.call(IMPORT, operation_id="invalid-emoji", contacts=contacts)
        self.assertEqual(result["error"]["kind"], "invalid_request")
        self.assertNotIn("outcome", result)
        self.no_private_data(result)
        self.assertFalse(self.calls)
        self.assertIsNone(self.core.journal.db.execute(
            "SELECT id FROM operations WHERE id='invalid-emoji'").fetchone())

    async def test_complete_native_import_serialization_failure_is_private_and_local(self):
        contacts = copy.deepcopy(CONTACTS)
        # Simulate a native converter yielding an unrepresentable entity
        # after successful model validation. Use the actual SDK serializer
        # on the full synthetic batch, never the sender's error-log branch.
        invalid_native = types.MessageEntityCustomEmoji(
            offset=0, length=1, document_id=2**63)
        with patch("telyx.native_phonebook.native_entities", return_value=[invalid_native]):
            with self.assertLogs(level="WARNING") as logs:
                result = await self.call(IMPORT, operation_id="invalid-native-wire", contacts=contacts)
        self.assertEqual(result["error"]["kind"], "phonebook_request_not_serializable")
        self.assertEqual(result["error"]["error_type"], "error")
        self.assertNotIn("outcome", result)
        self.assertNotIn("progress", result)
        self.assertNotIn("operation_id", result)
        self.no_private_data(result)
        self.no_private_data(logs.output)
        self.assertFalse(any("ImportContactsRequest" in line or "InputPhoneContact" in line
                             for line in logs.output))
        self.assertFalse(self.calls)
        self.client.assert_not_awaited()
        self.assertIsNone(self.core.journal.db.execute(
            "SELECT id FROM operations WHERE id='invalid-native-wire'").fetchone())
        # No durable reservation or uncertain effect: corrected input can
        # reuse the intended ID.
        self.mode = None
        recovered = await self.call(IMPORT, operation_id="invalid-native-wire", contacts=CONTACTS)
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(len(self.calls), 1)

    async def test_large_valid_formatted_batch_preflight_uses_same_native_request(self):
        contacts = [{"phone": "+" + str(12025550000+i), "first_name": NAME} for i in range(1500)]
        contacts[0]["note"] = {"text": "Synthetic", "entities": [
            {"kind": "MessageEntityCustomEmoji", "offset": 0, "length": 1,
             "document_id": 2**63-1},
            {"kind": "MessageEntityFormattedDate", "offset": 1, "length": 1,
             "date": "2026-12-05T00:00:00+00:00"}]}
        serialized = []
        original = functions.contacts.ImportContactsRequest._bytes

        def observe(request):
            # The initial serialization must precede journal reservation.
            row = self.core.journal.db.execute(
                "SELECT response FROM operations WHERE id='large-format'").fetchone()
            serialized.append((request, row is not None))
            return original(request)

        async def receive(request):
            self.assertEqual(len(serialized), 1)
            self.assertIs(serialized[0][0], request)
            self.assertFalse(serialized[0][1])
            self.assertEqual(len(request.contacts), len(contacts))
            self.assertEqual(request.contacts[0].note.entities[0].document_id, 2**63-1)
            self.assertIsInstance(request.contacts[0].note.entities[1], types.MessageEntityFormattedDate)
            bytes(request)
            self.assertTrue(serialized[-1][1])
            return types.contacts.ImportedContacts(
                [types.ImportedContact(HUMAN.id, i) for i in range(len(contacts))], [], [], [])

        self.client.side_effect = receive
        with patch.object(functions.contacts.ImportContactsRequest, "_bytes", observe):
            result = await self.call(IMPORT, operation_id="large-format", contacts=contacts)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["entry_count"], len(contacts))
        self.assertTrue(result["result"]["complete"])
        self.assertEqual(len(serialized), 2)
        self.no_private_data(result)
        self.no_private_data(self.core.journal.db.execute(
            "SELECT intent,response FROM operations WHERE id='large-format'").fetchone())

    async def test_private_request_capacity_matches_actual_sdk_packer_and_wrapper(self):
        from telethon import TelegramClient
        from telethon.extensions.messagepacker import MessagePacker
        from telethon.network.requeststate import RequestState
        from telethon.tl.core.messagecontainer import MessageContainer
        from telethon.tl.core.tlmessage import TLMessage

        maximum = MessageContainer.MAXIMUM_SIZE - TLMessage.SIZE_OVERHEAD

        async def pack(request):
            # Real SDK serialization and packing, with no connection,
            # authentication, encryption or provider effects.
            state = RequestState(request)
            writer = Mock()
            writer.write_data_as_message.return_value = 1
            packer = MessagePacker(writer, {
                "telethon.extensions.messagepacker": logging.getLogger("telethon.extensions.messagepacker")})
            packer.append(state)
            batch, _ = await packer.get()
            return state, writer, batch

        for method in (IMPORT, REMOVE):
            for wrapped in (False, True):
                with self.subTest(method=method, wrapped=wrapped):
                    client = TelegramClient(MemorySession(), 1, "synthetic",
                                            receive_updates=not wrapped, request_retries=0,
                                            raise_last_call_error=True)
                    self.session.fake = client
                    op = f"capacity-{method}-{wrapped}"

                    def payload(padding):
                        # Deliberately large synthetic strings test the native
                        # wire boundary, not provider phone/name eligibility.
                        if method == IMPORT:
                            return {"contacts": [{**CONTACTS[0], "first_name": NAME + "x"*padding}]}
                        return {"phones": [PHONE + "0"*padding]}

                    def native_request(args):
                        if method == IMPORT:
                            row = args["contacts"][0]
                            note = types.TextWithEntities(NOTE, [types.MessageEntityBold(0, 9)])
                            request = functions.contacts.ImportContactsRequest([
                                types.InputPhoneContact(0, row["phone"], row["first_name"],
                                                        row["last_name"], note=note)])
                        else:
                            request = functions.contacts.DeleteByPhonesRequest(args["phones"])
                        return functions.InvokeWithoutUpdatesRequest(request) if wrapped else request

                    # Begin beyond the short TL-string encoding threshold so
                    # adding multiples of four increases wire size exactly.
                    initial = 256
                    base_size = len(bytes(native_request(payload(initial))))
                    padding = initial + maximum - base_size
                    fits, exceeds = payload(padding), payload(padding+4)
                    self.assertEqual(len(bytes(native_request(fits))), maximum)
                    self.assertEqual(len(bytes(native_request(exceeds))), maximum+4)

                    async def receive(request, **kwargs):
                        self.assertEqual(isinstance(request, functions.InvokeWithoutUpdatesRequest), wrapped)
                        state, writer, batch = await pack(request)
                        self.assertEqual(len(state.data), maximum)
                        self.assertEqual(len(batch), 1)
                        self.assertIs(batch[0], state)
                        writer.write_data_as_message.assert_called_once()
                        # Resolve the real RequestState future synthetically.
                        response = (types.contacts.ImportedContacts([types.ImportedContact(HUMAN.id, 0)],
                                                                    [], [], [])
                                    if method == IMPORT else True)
                        state.future.set_result(response)
                        return await state.future

                    sender = SimpleNamespace(send=AsyncMock(side_effect=receive))
                    client._sender = sender
                    with self.assertNoLogs(level="WARNING"):
                        result = await self.call(method, operation_id=op, **exceeds)
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["error"]["kind"], "phonebook_request_too_large")
                    self.assertEqual(result["error"]["serialized_bytes"], maximum+4)
                    self.assertEqual(result["error"]["max_serialized_bytes"], maximum)
                    self.assertNotIn("outcome", result)
                    self.assertNotIn("progress", result)
                    self.no_private_data(result)
                    sender.send.assert_not_awaited()
                    self.assertIsNone(self.core.journal.db.execute(
                        "SELECT id FROM operations WHERE id=?", (op,)).fetchone())

                    # The actual SDK independently rejects the same oversize
                    # state without even asking its message writer to run.
                    with self.assertLogs("telethon.extensions.messagepacker", level="WARNING") as logs:
                        state, writer, batch = await pack(native_request(exceeds))
                    self.assertIsNone(batch)
                    writer.write_data_as_message.assert_not_called()
                    with self.assertRaises(ValueError):
                        await state.future
                    self.no_private_data(logs.output)

                    # The exact boundary must remain usable, including the
                    # corrected-input reuse of the unreserved operation ID.
                    result = await self.call(method, operation_id=op, **fits)
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(result["outcome"], "confirmed")
                    self.assertEqual(result["result"]["entry_count"], 1)
                    self.no_private_data(result)
                    sender.send.assert_awaited_once()
                    self.assertEqual(await self.call(method, operation_id=op, **fits), result)
                    sender.send.assert_awaited_once()

    async def test_export_native_scope_private_artifact_and_exact_replay(self):
        ref, r = await self.exported()
        self.no_private_data(r)
        self.assertEqual(r["result"]["entry_count"], 2)
        self.assertEqual(r["progress"]["stage"], "takeout_finished")
        self.assertIsNone(self.sdk.takeout_id)
        self.assertEqual(self.sdk.save.call_count, 2)
        self.assertEqual(self.sender.send.await_count, 3)
        self.client.assert_not_awaited()
        self.assertTrue(self.calls[-1].query.success)
        self.assertEqual(await self.call(EXPORT, operation_id="export"), r)
        self.assertEqual(len(self.calls), 3)
        read = await self.call(READ, artifact=ref)
        self.assertTrue(read["ok"], read)
        self.assertEqual(read["result"]["format"], FORMAT)
        self.assertEqual(read["result"]["contacts"], [
            {"phone": PHONE, "first_name": NAME, "last_name": "Example", "date": NOW.isoformat()},
            {"phone": PHONE2, "first_name": "", "last_name": "", "date": None}])
        store = self.core.phonebook_artifacts(SimpleNamespace(**ACCOUNT))
        path = store.paths(PRIVATE_PHONEBOOK_METHODS[READ].model.model_validate({**ACCOUNT,"artifact":ref}).artifact)[0]
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.assertEqual((await self.call(READ, operator=False, artifact=ref))["error"]["kind"], "operator_required")
        self.assertTrue((await self.call(DELETE, artifact=ref))["result"]["removed"])
        self.assertFalse((await self.call(DELETE, artifact=ref))["result"]["removed"])
        self.assertEqual((await self.call(READ, artifact=ref))["error"]["kind"], "artifact_incomplete")
        self.no_private_data(self.core.journal.db.execute("SELECT intent,response FROM operations").fetchall())

    async def test_artifact_integrity_and_separate_account_scope(self):
        ref, _ = await self.exported()
        req = PRIVATE_PHONEBOOK_METHODS[READ].model.model_validate({**ACCOUNT,"artifact":ref})
        store = self.core.phonebook_artifacts(req)
        path = store.paths(req.artifact)[0]
        path.write_bytes(b"x" * ref["size"])
        self.assertEqual((await self.call(READ, artifact=ref))["error"]["kind"], "artifact_integrity_mismatch")
        await self.core.sessions["bob"].connect()
        other = await self.core.dispatch(READ, {"network": "test", "account": "bob", "artifact": ref},
                                         trusted_caller="operator")
        self.assertEqual(other["error"]["kind"], "artifact_incomplete")
        deleted = await self.core.dispatch(DELETE, {"network": "test", "account": "bob", "artifact": ref},
                                           trusted_caller="operator")
        self.assertFalse(deleted["result"]["removed"])
        self.assertTrue(path.exists())

    async def test_preexisting_takeout_preserved_and_not_adopted(self):
        self.configure(active=NATIVE_ID)
        r = await self.call(EXPORT, operation_id="preexisting")
        self.assertEqual(r["error"]["kind"], "phonebook_takeout_already_active")
        self.assertEqual(self.sdk.takeout_id, NATIVE_ID)
        self.assertFalse(self.calls)
        r = await self.call(ABORT, operation_id="abort-unrelated", export_operation_id="preexisting")
        self.assertFalse(r["ok"], r)
        self.assertFalse(self.calls)

    async def test_init_delay_and_lost_initial_response(self):
        for mode, outcome in (("init_delay","provider_rejected"),("init_lost","outcome_unknown")):
            self.configure(mode)
            r = await self.call(EXPORT, operation_id=mode)
            self.assertEqual(r["outcome"], outcome, r)
            if mode == "init_delay":
                self.assertEqual(r["error"]["retry_after"], 600)
            self.assertEqual(r["progress"]["stage"], "takeout_init_submitted")
            self.assertIsNone(self.sdk.takeout_id)
            self.assertEqual(await self.call(EXPORT, operation_id=mode), r)
            self.assertEqual(len(self.calls), 1)
            self.assertFalse((await self.call(ABORT, operation_id="abort-"+mode, export_operation_id=mode))["ok"])
            self.assertEqual(len(self.calls), 1)

    async def test_read_failure_aborts_only_exact_owned_takeout(self):
        for mode in ("read_lost", "read_bad_shape", "read_migrate"):
            self.configure(mode)
            r = await self.call(EXPORT, operation_id=mode)
            self.assertEqual(r["outcome"], "outcome_unknown", r)
            self.assertEqual(r["progress"]["stage"], "takeout_aborted")
            self.assertIsNone(self.sdk.takeout_id)
            self.assertEqual(len(self.calls), 3)
            self.assertIsNone(self.calls[-1].query.success)
            self.client.assert_not_awaited()
            self.no_private_data(r)

    async def test_finish_unknown_preserves_artifact_and_requires_explicit_recovery(self):
        self.configure("finish_lost")
        r = await self.call(EXPORT, operation_id="lost")
        self.assertEqual(r["outcome"], "outcome_unknown", r)
        self.assertEqual(r["progress"]["stage"], "takeout_finish_submitted")
        self.assertEqual(self.sdk.takeout_id, NATIVE_ID)
        self.assertEqual(len(self.calls), 3)
        ref = r["progress"]["artifact"]
        self.assertTrue((await self.call(READ, artifact=ref))["ok"])
        self.assertEqual(await self.call(EXPORT, operation_id="lost"), r)
        self.assertEqual(len(self.calls), 3)
        self.mode = None
        args = {"operation_id": "recover", "export_operation_id": "lost"}
        recovered = await self.call(ABORT, **args)
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(recovered["result"]["basis"], "provider_acknowledged")
        self.assertIsNone(self.sdk.takeout_id)
        self.assertEqual(len(self.calls), 4)
        self.assertIsNone(self.calls[-1].query.success)
        parent = await self.call("account_operation", operation_id="lost")
        self.assertEqual(parent["outcome"], "outcome_unknown")
        self.assertEqual(parent["progress"]["stage"], "takeout_aborted")
        self.assertEqual(parent["progress"]["artifact"], ref)
        self.assertEqual(await self.call(ABORT, **args), recovered)
        again = await self.call(ABORT, operation_id="recover-again", export_operation_id="lost")
        self.assertEqual(again["result"]["basis"], "already_cleared_after_native_evidence")
        self.assertEqual(len(self.calls), 4)

    def fail_progress(self, operation_id, stage):
        original = self.core.journal.progress

        def progress(op, value, **kwargs):
            if op == operation_id and value.get("stage") == stage:
                raise OSError("synthetic journal progress failure")
            return original(op, value, **kwargs)

        return patch.object(self.core.journal, "progress", side_effect=progress)

    async def test_native_finish_ack_journal_failure_retains_owned_id(self):
        with self.fail_progress("export-lost", "takeout_finished"):
            result = await self.call(EXPORT, operation_id="export-lost")
        self.assertEqual(result["outcome"], "outcome_unknown", result)
        self.assertEqual(result["progress"]["stage"], "takeout_finish_submitted")
        self.assertEqual(self.sdk.takeout_id, NATIVE_ID)
        self.assertEqual(len(self.calls), 3)
        self.assertTrue(self.calls[-1].query.success)
        ref = result["progress"]["artifact"]
        self.assertTrue((await self.call(READ, artifact=ref))["ok"])
        self.no_private_data(result)
        self.assertEqual(await self.call(EXPORT, operation_id="export-lost"), result)
        self.assertEqual(len(self.calls), 3)
        await self.core.close()
        self.core = Core(self.state, adapter=NativeContextSession)
        self.session = self.core.sessions["alice"]
        self.client = self.session.fake
        self.configure("finish_invalid", active=NATIVE_ID)
        recovered = await self.call(ABORT, operation_id="recover",
                                    export_operation_id="export-lost")
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(recovered["result"]["basis"], "provider_takeout_invalid")
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(self.calls[0].query.success)
        self.assertIsNone(self.sdk.takeout_id)
        parent = await self.call("account_operation", operation_id="export-lost")
        self.assertEqual(parent["outcome"], "outcome_unknown")
        self.assertEqual(parent["progress"]["stage"], "takeout_invalid")
        self.assertTrue((await self.call(READ, artifact=ref))["ok"])
        self.no_private_data(parent)

    async def test_recovery_native_abort_ack_parent_write_failure_retains_id(self):
        await self.check_recovery_parent_failure(None, "takeout_aborted")

    async def test_recovery_native_invalid_parent_write_failure_retains_id(self):
        await self.check_recovery_parent_failure("finish_invalid", "takeout_invalid")

    async def check_recovery_parent_failure(self, mode, stage):
        self.configure("finish_lost")
        result = await self.call(EXPORT, operation_id="export-lost")
        self.assertEqual(result["outcome"], "outcome_unknown")
        ref = result["progress"]["artifact"]
        self.mode = mode
        with self.fail_progress("export-lost", stage):
            recovered = await self.call(ABORT, operation_id="recover-lost",
                                        export_operation_id="export-lost")
        self.assertEqual(recovered["outcome"], "outcome_unknown", recovered)
        self.assertEqual(recovered["progress"]["stage"], "takeout_abort_submitted")
        parent = await self.call("account_operation", operation_id="export-lost")
        self.assertEqual(parent["outcome"], "outcome_unknown")
        self.assertEqual(parent["progress"]["stage"], "takeout_abort_submitted")
        self.assertEqual(self.sdk.takeout_id, NATIVE_ID)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(await self.call(ABORT, operation_id="recover-lost",
                                        export_operation_id="export-lost"), recovered)
        self.assertEqual(len(self.calls), 4)
        self.mode = "finish_invalid"
        recovered = await self.call(ABORT, operation_id="recover-again",
                                    export_operation_id="export-lost")
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(recovered["result"]["basis"], "provider_takeout_invalid")
        self.assertEqual(len(self.calls), 5)
        self.assertIsNone(self.sdk.takeout_id)
        parent = await self.call("account_operation", operation_id="export-lost")
        self.assertEqual(parent["outcome"], "outcome_unknown")
        self.assertEqual(parent["progress"]["stage"], "takeout_invalid")
        self.assertEqual(parent["progress"]["artifact"], ref)
        self.assertTrue((await self.call(READ, artifact=ref))["ok"])
        self.no_private_data(parent)

    async def test_recovery_attempt_write_failure_after_parent_terminal_needs_no_new_rpc(self):
        self.configure("finish_lost")
        result = await self.call(EXPORT, operation_id="export-lost")
        self.assertEqual(result["outcome"], "outcome_unknown")
        self.mode = None
        with self.fail_progress("recover-lost", "takeout_aborted"):
            recovered = await self.call(ABORT, operation_id="recover-lost",
                                        export_operation_id="export-lost")
        self.assertEqual(recovered["outcome"], "outcome_unknown", recovered)
        self.assertEqual(self.sdk.takeout_id, NATIVE_ID)
        parent = await self.call("account_operation", operation_id="export-lost")
        self.assertEqual(parent["progress"]["stage"], "takeout_aborted")
        self.assertEqual(parent["outcome"], "outcome_unknown")
        recovered = await self.call(ABORT, operation_id="recover-again",
                                    export_operation_id="export-lost")
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(recovered["result"]["basis"], "cleared_after_native_evidence")
        self.assertIsNone(self.sdk.takeout_id)
        self.assertEqual(len(self.calls), 4)

    async def test_initial_ownership_write_failure_then_uncertain_abort_preserves_recovery(self):
        self.configure("finish_lost")
        with self.fail_progress("init-lost", "takeout_active"):
            result = await self.call(EXPORT, operation_id="init-lost")
        self.assertEqual(result["outcome"], "outcome_unknown", result)
        self.assertEqual(result["progress"]["stage"], "takeout_abort_submitted")
        self.assertEqual(self.sdk.takeout_id, NATIVE_ID)
        self.assertEqual(len(self.calls), 2)
        self.assertIsNone(self.calls[-1].query.success)
        self.no_private_data(result)
        self.mode = None
        recovered = await self.call(ABORT, operation_id="recover",
                                    export_operation_id="init-lost")
        self.assertTrue(recovered["ok"], recovered)
        self.assertIsNone(self.sdk.takeout_id)
        self.assertEqual(len(self.calls), 3)
        self.assertIsNone(self.calls[-1].query.success)

    async def test_native_finish_ack_survives_local_save_failure(self):
        self.sdk.save.side_effect = [None, OSError("synthetic session save failure")]
        r = await self.call(EXPORT, operation_id="save-failed")
        self.assertEqual(r["outcome"], "outcome_unknown", r)
        self.assertEqual(r["progress"]["stage"], "takeout_finished")
        self.assertTrue((await self.call(READ, artifact=r["progress"]["artifact"]))["ok"])
        self.assertIsNone(self.sdk.takeout_id)
        self.assertEqual(len(self.calls), 3)
        # A restart can reload the old persisted ID; the durable native
        # acknowledgement permits clearing it without a second finish.
        self.configure(active=NATIVE_ID)
        recovered = await self.call(ABORT, operation_id="clear-stale",
                                    export_operation_id="save-failed")
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(recovered["result"]["basis"], "cleared_after_native_evidence")
        self.assertIsNone(self.sdk.takeout_id)
        self.sdk.save.assert_called_once()
        self.assertFalse(self.calls)
        parent = await self.call("account_operation", operation_id="save-failed")
        self.assertEqual(parent["outcome"], "outcome_unknown")

    async def test_recovery_rejects_unrelated_takeout_or_changed_authorization(self):
        self.configure("finish_false")
        r = await self.call(EXPORT, operation_id="lost")
        self.assertEqual(r["outcome"], "outcome_unknown")
        self.sdk.takeout_id = NATIVE_ID + 1
        r = await self.call(ABORT, operation_id="wrong-id", export_operation_id="lost")
        self.assertEqual(r["error"]["kind"], "phonebook_takeout_ownership_unconfirmed")
        self.assertEqual(self.sdk.takeout_id, NATIVE_ID+1)
        self.sdk.takeout_id = NATIVE_ID
        self.sdk.auth_key.key_id += 1
        r = await self.call(ABORT, operation_id="wrong-auth", export_operation_id="lost")
        self.assertEqual(r["error"]["kind"], "phonebook_takeout_ownership_unconfirmed")
        self.assertEqual(self.sdk.takeout_id, NATIVE_ID)
        self.assertEqual(len(self.calls), 3)

    async def test_restart_recovery_native_invalid_not_successful_prior_export(self):
        self.configure("finish_lost")
        r = await self.call(EXPORT, operation_id="lost")
        self.assertEqual(r["outcome"], "outcome_unknown")
        await self.core.close()
        self.core = Core(self.state, adapter=NativeContextSession)
        self.session = self.core.sessions["alice"]
        self.client = self.session.fake
        self.configure("finish_invalid", active=NATIVE_ID)
        r = await self.call(ABORT, operation_id="recover", export_operation_id="lost")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["basis"], "provider_takeout_invalid")
        self.assertIsNone(self.sdk.takeout_id)
        self.assertEqual(len(self.calls), 1)
        parent = await self.call("account_operation", operation_id="lost")
        self.assertEqual(parent["outcome"], "outcome_unknown")
        self.assertEqual(parent["progress"]["stage"], "takeout_invalid")

    async def test_exact_backup_restore_preserves_artifact_and_owned_recovery(self):
        import tempfile
        from pathlib import Path
        from telyx.backup import create, restore

        self.configure("finish_lost")
        result = await self.call(EXPORT, operation_id="lost")
        self.assertEqual(result["outcome"], "outcome_unknown")
        ref = result["progress"]["artifact"]
        before = (await self.call(READ, artifact=ref))["result"]
        old_key = self.core.phonebook_session_key(SimpleNamespace(**ACCOUNT))
        await self.core.close()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "snapshot"
            self.assertTrue(create(self.state, archive)["ok"])
            old = self.state
            restored = root / "restored"
            restore_result = restore(restored, archive)
            self.assertTrue(restore_result["ok"], restore_result)
            self.state = restored
            self.core = Core(restored, adapter=NativeContextSession)
            self.session = self.core.sessions["alice"]
            self.client = self.session.fake
            # The actual provider state is modeled, not reauthenticated.
            self.configure(active=NATIVE_ID)
            self.assertNotEqual((restored/"alice.session").stat().st_ino, (old/"alice.session").stat().st_ino)
            self.assertEqual(self.core.phonebook_session_key(SimpleNamespace(**ACCOUNT)), old_key)
            self.assertEqual((await self.call(READ, artifact=ref))["result"], before)
            prefix = restore_result["result"]["new_id_prefix"]
            recovered = await self.call(ABORT, operation_id=prefix+"recover", export_operation_id="lost")
            self.assertTrue(recovered["ok"], recovered)
            self.assertIsNone(self.sdk.takeout_id)
            self.assertEqual(len(self.calls), 1)
            await self.core.close()
        self.state = old
        self.core = Core(old, adapter=NativeContextSession)

    async def test_context_change_never_sends_takeout_id_on_other_dc(self):
        self.configure("read_changed_dc")
        r = await self.call(EXPORT, operation_id="changed")
        self.assertEqual(r["outcome"], "outcome_unknown", r)
        self.assertEqual(self.sdk.takeout_id, NATIVE_ID)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(r["progress"]["stage"], "takeout_active")
        self.client.assert_not_awaited()
        self.sender._connection._dc_id = 2
        self.mode = None
        r = await self.call(ABORT, operation_id="abort", export_operation_id="changed")
        self.assertTrue(r["ok"], r)
        self.assertIsNone(self.sdk.takeout_id)
        self.assertEqual(len(self.calls), 3)

    async def test_transport_cancellation_shields_owned_effect(self):
        self.configure("read_blocked")
        task = asyncio.create_task(self.call(EXPORT, operation_id="cancelled-caller"))
        await asyncio.wait_for(self.entered.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        operation = self.core.mutations["cancelled-caller"]
        self.release.set()
        result = await asyncio.wait_for(operation, 3)
        self.assertTrue(result["ok"], result)
        self.assertIsNone(self.sdk.takeout_id)
        self.assertEqual(len(self.calls), 3)

    async def test_native_operation_cancellation_attempts_abort_and_retains_unknown(self):
        self.configure("read_blocked")
        task = asyncio.create_task(self.call(EXPORT, operation_id="cancelled-effect"))
        await asyncio.wait_for(self.entered.wait(), 2)
        self.core.mutations["cancelled-effect"].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        r = await self.call("account_operation", operation_id="cancelled-effect")
        self.assertEqual(r["outcome"], "outcome_unknown", r)
        self.assertEqual(r["progress"]["stage"], "takeout_aborted")
        self.assertIsNone(self.sdk.takeout_id)
        self.assertEqual(len(self.calls), 3)

    async def test_real_private_unix_api_and_machine_cli(self):
        import uvicorn
        from telyx.local_api import PrivateSocket, api_app, request
        listeners = [PrivateSocket(self.state/name) for name in ("api.sock", "operator.sock")]
        servers = [uvicorn.Server(uvicorn.Config(api_app(self.core,operator=operator),
                   log_level="critical",lifespan="off")) for operator in (False,True)]
        tasks = [asyncio.create_task(server.serve(sockets=[listener.sock]))
                 for server,listener in zip(servers,listeners)]
        process = None
        try:
            async with asyncio.timeout(10):
                while not all(server.started for server in servers):
                    self.assertTrue(all(not task.done() for task in tasks))
                    await asyncio.sleep(.02)
            payload = {**ACCOUNT, "operation_id":"cli-private"}
            expected = await request(self.state, EXPORT, payload, operator=True)
            self.assertTrue(expected["ok"], expected)
            self.assertEqual((await request(self.state, EXPORT, payload))["error"]["kind"], "operator_required")
            for method, data, result in (
                (EXPORT, payload, expected),
                (READ, {**ACCOUNT,"artifact":expected["result"]["artifact"]},
                 await request(self.state,READ,{**ACCOUNT,"artifact":expected["result"]["artifact"]},operator=True)),
                ("account_operation",payload,expected)):
                process=await asyncio.create_subprocess_exec(sys.executable,"-m","telyx.cli","--state",
                    str(self.state),"operator-call",method,stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                out,err=await asyncio.wait_for(process.communicate(json.dumps(data).encode()),10)
                self.assertEqual(process.returncode,0,err)
                self.assertEqual(json.loads(out),result)
            # Real delegated Unix HTTP and MCP must project the same list.
            from mcp.client import Client
            from telyx.mcp_adapter import make_mcp
            empty = {"ok": True, "result": {"operations": [], "next_offset": None,
                     "skipped_unavailable": 0, "basis": "local_journal"}}
            async with Client(make_mcp(self.state)) as mcp_client:
                for query in ({**ACCOUNT, "limit": 1},
                              {**ACCOUNT, "action": EXPORT, "outcome": "confirmed", "limit": 1}):
                    self.assertEqual(await request(self.state, "account_operation_list", query), empty)
                    response = await mcp_client.call_tool("telyx_account_operation_list", query)
                    self.assertFalse(response.is_error)
                    self.assertEqual(response.structured_content, empty)
                await self.seed_history([("ordinary", "account_profile_update", "confirmed",
                                          "2027-01-01T00:00:00Z", {})])
                first = {**ACCOUNT, "limit": 1}
                expected_page = await request(self.state, "account_operation_list", first)
                self.assertEqual([r["operation_id"] for r in expected_page["result"]["operations"]],
                                 ["ordinary"])
                self.assertEqual(expected_page["result"]["skipped_unavailable"], 0)
                response = await mcp_client.call_tool("telyx_account_operation_list", first)
                self.assertEqual(response.structured_content, expected_page)
                self.assertEqual(await request(self.state, "account_operation_list", {**first, "offset": 1}), empty)
                owner_page = await request(self.state, "account_operation_list", first, operator=True)
                self.assertEqual([r["operation_id"] for r in owner_page["result"]["operations"]],
                                 ["cli-private"])
            self.assertEqual(len(self.calls),3)
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            for server in servers:
                server.should_exit=True
            try:
                await asyncio.wait_for(asyncio.gather(*tasks),10)
            finally:
                for listener in listeners:
                    listener.close()


class PhonebookContractTests(unittest.IsolatedAsyncioTestCase):
    def test_private_registry_and_native_shape(self):
        self.assertTrue(PRIVATE_PHONEBOOK_METHODS.keys().isdisjoint(CORE_METHODS))
        self.assertTrue(PRIVATE_PHONEBOOK_METHODS.keys().isdisjoint(PUBLIC_METHODS))
        self.assertEqual(PRIVATE_PHONEBOOK_MUTATIONS, {IMPORT,REMOVE,EXPORT,ABORT})
        model = PRIVATE_PHONEBOOK_METHODS[IMPORT].model
        rows = [{"phone": "+" + str(12025550000+i), "first_name":"Fixture"} for i in range(1500)]
        req = model.model_validate({**ACCOUNT,"operation_id":"large-offline","contacts":rows})
        self.assertEqual(len(req.contacts),1500)
        with self.assertRaises(ValidationError):
            model.model_validate({**ACCOUNT,"operation_id":"wrong","contacts":[{"phone":True,"first_name":"X"}]})

    async def test_sqlite_takeout_retirement_waits_for_durable_terminal_evidence(self):
        # Exercise actual SDK SQLite persistence with no authentication or
        # network. The native sender and identity guard are synthetic.
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory)/"synthetic.session")
            progress = []
            def record(value):
                if value["stage"] == "takeout_finished":
                    raise OSError("synthetic terminal journal failure")
                progress.append(value)
            sdk = SQLiteSession(path)
            try:
                sdk.set_dc(2, "127.0.0.1", 443)
                sdk.save()
                sender = SimpleNamespace(_connection=SimpleNamespace(_dc_id=2),
                                         send=AsyncMock(side_effect=[types.account.Takeout(NATIVE_ID), True]))
                client = SimpleNamespace(session=sdk, _sender=sender)
                takeout = Takeout(client,"offline",lambda:None,lambda:"synthetic-key",record)
                await takeout.start()
                with self.assertRaises(OSError):
                    await takeout.finish(True)
                self.assertEqual(sdk.takeout_id, NATIVE_ID)
                self.assertEqual(progress[-1]["stage"], "takeout_finish_submitted")
                self.assertEqual(sender.send.await_count, 2)
            finally:
                sdk.close()
            sdk = SQLiteSession(path)
            try:
                self.assertEqual(sdk.takeout_id, NATIVE_ID)
                sender = SimpleNamespace(_connection=SimpleNamespace(_dc_id=2),
                                         send=AsyncMock(side_effect=errors.TakeoutInvalidError(None)))
                client = SimpleNamespace(session=sdk, _sender=sender)
                recovery = Takeout(client,"offline",lambda:None,lambda:"synthetic-key",progress.append)
                previous = {"intent":{"action":EXPORT}, "outcome":"outcome_unknown", "progress":progress[-1]}
                self.assertIsNone(recovery.adopt(previous))
                self.assertEqual(await recovery.finish(False,recovery=True), "provider_takeout_invalid")
                self.assertEqual(progress[-1]["stage"], "takeout_invalid")
                self.assertIsNone(sdk.takeout_id)
                self.assertEqual(sender.send.await_count, 1)
            finally:
                sdk.close()
            sdk = SQLiteSession(path)
            try:
                self.assertIsNone(sdk.takeout_id)
            finally:
                sdk.close()

    async def test_sqlite_initial_ownership_record_precedes_session_setter(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            sdk = SQLiteSession(str(Path(directory)/"synthetic.session"))
            try:
                sdk.set_dc(2, "127.0.0.1", 443)
                sdk.save()
                progress = []
                sender = SimpleNamespace(_connection=SimpleNamespace(_dc_id=2),
                                         send=AsyncMock(side_effect=[types.account.Takeout(NATIVE_ID), True]))
                client = SimpleNamespace(session=sdk, _sender=sender)
                takeout = Takeout(client,"offline",lambda:None,lambda:"synthetic-key",progress.append)
                # The SDK setter itself writes SQLite, before save().
                with patch.object(sdk, "_update_session_table", side_effect=OSError("synthetic setter failure")):
                    with self.assertRaises(OSError):
                        await takeout.start()
                self.assertEqual(progress[-1]["stage"], "takeout_active")
                self.assertEqual(progress[-1]["takeout_ref"], takeout.reference(NATIVE_ID))
                self.assertEqual(sdk.takeout_id, NATIVE_ID)
                self.assertEqual(sender.send.await_count, 1)
                self.assertEqual(await takeout.finish(False), "provider_acknowledged")
                self.assertEqual(progress[-1]["stage"], "takeout_aborted")
                self.assertIsNone(sdk.takeout_id)
                self.assertEqual(sender.send.await_count, 2)
            finally:
                sdk.close()

    async def test_actual_sdk_generic_migration_not_used_for_takeout(self):
        from telethon import TelegramClient
        client=TelegramClient(MemorySession(),1,"synthetic",request_retries=0,raise_last_call_error=True)
        client.session.set_dc(2,"127.0.0.1",443)
        sender=SimpleNamespace(_connection=SimpleNamespace(_dc_id=2),send=AsyncMock())
        client._sender=sender
        client._switch_dc=AsyncMock()
        progress=[]
        t=Takeout(client,"offline",lambda:None,lambda:"synthetic-key",progress.append)
        sender.send.side_effect=[types.account.Takeout(NATIVE_ID), errors.UserMigrateError(None,capture=4), True]
        await t.start()
        with self.assertRaises(errors.UserMigrateError):
            await t.read()
        self.assertEqual(client.session.dc_id,2)
        self.assertEqual(client.session.takeout_id,NATIVE_ID)
        client._switch_dc.assert_not_awaited()
        await t.finish(False)
        self.assertIsNone(client.session.takeout_id)
        self.assertEqual(sender.send.await_count,3)
        self.assertNotIn(str(NATIVE_ID),json.dumps(progress))
