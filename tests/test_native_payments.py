# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native invoice form reads through the shared Core, without payment effects."""
import copy
import json
import unittest

from telethon import functions, types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from fixture_peers import ContextFixture, HUMAN, OTHER_CHANNEL, native_message


class NativePaymentTests(ContextFixture, unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        message=native_message(HUMAN,mid=71,text="",outgoing=False)
        message.media=types.MessageMediaInvoice("Fixture","Synthetic invoice","XTR",3,"fixture_start",test=True)
        invoice=types.Invoice("XTR",[types.LabeledPrice("Fixture",3)],test=True)
        form=types.payments.PaymentFormStars(6234567890123456789,202,"Fixture","Synthetic invoice",invoice,[])
        state={"form":form}
        requests=[]
        async def read(entity,*,ids):
            self.assertEqual(ids,71)
            return copy.deepcopy(message)
        async def native(request):
            requests.append(request)
            self.assertIsInstance(request,functions.payments.GetPaymentFormRequest)
            self.assertEqual(request.invoice.msg_id,71)
            self.assertEqual(peer_id(request.invoice.peer),HUMAN.id)
            bytes(request)
            return copy.deepcopy(state["form"])
        self.client.get_messages.side_effect=read
        self.client.side_effect=native
        return message,state,requests

    async def test_exact_invoice_form_read_and_no_charge(self):
        message,state,requests=self.fixture()
        result=await self.call("human","invoice_form_read",message_id=71)
        self.assertTrue(result["ok"],result)
        row=result["result"]
        self.assertEqual(row["merchant_bot_id"],202)
        self.assertEqual(row["form_invoice"]["currency"],"XTR")
        self.assertEqual(row["form_invoice"]["prices"],[{"label":"Fixture","amount":3}])
        self.assertEqual(row["form_invoice"]["total_amount"],3)
        self.assertTrue(row["form_invoice"]["test"])
        self.assertTrue(row["message_form_matches"])
        self.assertFalse(row["payment_submitted"])
        self.assertEqual(len(requests),1)
        self.assertNotIn("6234567890123456789",json.dumps(row))
        self.assertNotIn("fixture_start",json.dumps(row))
        state["form"].invoice.prices[0].amount=4
        changed=await self.call("human","invoice_form_read",message_id=71)
        self.assertTrue(changed["ok"],changed)
        self.assertFalse(changed["result"]["message_form_matches"])
        self.assertEqual(changed["result"]["form_invoice"]["total_amount"],4)

    async def test_native_invoice_receipt_reference_and_wrong_peer(self):
        message,state,requests=self.fixture()
        message.peer_id=types.PeerChannel(OTHER_CHANNEL.id)
        bad=await self.call("human","invoice_form_read",message_id=71)
        self.assertFalse(bad["ok"],bad)
        self.assertEqual(bad["error"]["kind"],"native_invoice_message_identity_unconfirmed")
        self.assertFalse(requests)
        message.peer_id=types.PeerUser(HUMAN.id)
        message.media.receipt_msg_id=72
        paid=await self.call("human","invoice_form_read",message_id=71)
        self.assertTrue(paid["ok"],paid)
        self.assertTrue(paid["result"]["receipt_available"])
        self.assertFalse(paid["result"]["form_available"])
        self.assertEqual(paid["result"]["message_invoice"]["receipt_message_id"],72)
        self.assertFalse(requests)
        message.media=None
        bad=await self.call("human","invoice_form_read",message_id=71)
        self.assertEqual(bad["error"]["kind"],"native_invoice_message_required")
        self.assertFalse(requests)

    async def test_private_provider_form_fields_and_merchant_authority(self):
        message,state,requests=self.fixture()
        message.media.currency="USD"
        message.media.total_amount=100
        state["form"]=types.payments.PaymentForm(6234567890123456789,202,"Fixture","Synthetic invoice",
            types.Invoice("USD",[types.LabeledPrice("Fixture",100)],test=True),404,
            "https://example.test/payment?token=secret-value",[],native_params=types.DataJSON('{"key":"private"}'),
            saved_credentials=[types.PaymentSavedCredentialsCard("private-card-id","Card")])
        result=await self.call("human","invoice_form_read",message_id=71)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["result"]["message_form_matches"])
        output=json.dumps(result)
        for value in ("secret-value","private-card-id","6234567890123456789","native_params","saved_credentials"):
            self.assertNotIn(value,output)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["invoice_form_read"],peer_ids=[HUMAN.id])
        denied=await self.call("human","invoice_form_read",message_id=71)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")

    async def test_retained_scenario_rechecks_merchant(self):
        self.fixture()
        plan={"run_id":"invoice-form-merchant","steps":[{"id":"form","action":"invoice_form_read",
              "scope":{"network":"main","account":"alice","target":"human"},"args":{"message_id":71}}]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["invoice_form_read","scenario_status"],peer_ids=[HUMAN.id])
        denied=await self.core.dispatch("scenario_status",{"run_id":"invoice-form-merchant"})
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["invoice_form_read","scenario_status"],peer_ids=[HUMAN.id,202])
        retained=await self.core.dispatch("scenario_status",{"run_id":"invoice-form-merchant"})
        self.assertTrue(retained["ok"],retained)


    async def test_paid_message_revenue_preserves_gross_and_scope(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="full_management")
        calls=[]
        async def native(request):
            self.assertIsInstance(request,functions.account.GetPaidMessagesRevenueRequest)
            self.assertEqual(request.user_id.user_id,HUMAN.id)
            self.assertIsNone(request.parent_peer)
            bytes(request)
            calls.append(request)
            return types.account.PaidMessagesRevenue(37)
        self.client.side_effect=native
        result=await self.call("human","paid_message_revenue_read")
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["total_nonrefunded_spent_stars"],37)
        self.assertFalse(result["result"]["settlement_verified"])
        self.assertEqual(result["result"]["sender_id"],HUMAN.id)
        self.assertEqual(len(calls),1)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
            methods=["paid_message_revenue_read"],peer_ids=[202])
        denied=await self.call("human","paid_message_revenue_read")
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(len(calls),1)
