# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from telethon import types

from telyx.config import TelyxError
from telyx.core import Core, operation_intent
from telyx.models import SendPayload
from telyx.telegram import TelegramAccount, serialize_message
from telyx.store import encode
from fixture_core import FakeSession, SCOPE, config
from fixture_media import message
from fixture_scenarios import step, ref


CONTACT = {"kind":"contact","phone_number":"+12025550123",
           "first_name":"Synthetic","last_name":"Fixture","vcard":""}
LOCATION = {"kind":"location","latitude":0.125,"longitude":-0.25}
BUTTONS = [(CONTACT, types.ButtonTypeRequestPhone(), types.MessageMediaContact(
    phone_number="12025550123",first_name="Synthetic",last_name="Fixture",vcard="",user_id=0)),
    (LOCATION,types.ButtonTypeRequestGeoLocation(),types.MessageMediaGeo(
        geo=types.GeoPoint(lat=0.125,long=-0.25,access_hash=9)))]


class PayloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = TelegramAccount(SimpleNamespace(network="main"),Mock(),Mock(),Mock(),Mock())
        self.session.user_id = 101
        self.bot = types.User(id=202,bot=True,username="fixture_bot")
        self.client = AsyncMock()
        self.session.resolve = AsyncMock(return_value=(self.client,self.bot))

    async def test_explicit_native_contact_location_and_exact_request_button(self):
        for payload, native_button, native_result in BUTTONS:
            incoming = message(mid=50,outgoing=False,text="Request fixture")
            incoming.reply_markup = types.ReplyKeyboardMarkup(rows=[types.KeyboardButtonRow(
                buttons=[types.KeyboardButton(text="Provide fixture",type=native_button)])])
            key = serialize_message(incoming,"main",101,202)["buttons"][0][0]["button_key"]
            req = SendPayload.model_validate({**SCOPE,"operation_id":payload["kind"],
                "payload":payload,"button":{"message_id":50,"row":0,"column":0,"button_key":key}})
            self.client.get_messages.return_value = incoming
            self.client.send_file.return_value = message(native_result,mid=71,text="")
            result = await (await self.session.prepare("send_payload",req))()
            self.assertTrue(result["payload_verified"])
            self.assertEqual(result["button_message_id"],50)
            self.assertEqual(result["media"]["kind"],payload["kind"])
            self.assertEqual(result["media"]["fields_sha256"],operation_intent("send_payload",req)["fields_sha256"])
            self.assertNotIn(CONTACT["phone_number"],encode(result))
            self.assertNotIn("access_hash",encode(result))
            sent_media = self.client.send_file.call_args.args[1]
            self.assertIsInstance(sent_media,types.InputMediaContact if payload["kind"]=="contact" else types.InputMediaGeoPoint)
            self.client.send_file.reset_mock()
            req.button.button_key = "stale"
            with self.assertRaisesRegex(TelyxError,"button_identity_changed"):
                await self.session.prepare("send_payload",req)
            self.client.send_file.assert_not_awaited()

    async def test_venue_live_location_and_dice_native_media(self):
        from telyx.native_payload import native_media,verify_payload,payload_metadata
        geo=types.GeoPoint(lat=0.125,long=-0.25,access_hash=9)
        cases=[
            ({"kind":"venue","latitude":0.125,"longitude":-0.25,"title":"Fixture","address":"Synthetic"},
             types.InputMediaVenue,types.MessageMediaVenue(geo,"Fixture","Synthetic","","","")),
            ({"kind":"live_location","latitude":0.125,"longitude":-0.25,"period":600,"heading":90},
             types.InputMediaGeoLive,types.MessageMediaGeoLive(geo,600,heading=90)),
            ({"kind":"dice","emoji":"🎲"},types.InputMediaDice,types.MessageMediaDice(4,"🎲"))]
        for i,(payload,expected,observed) in enumerate(cases):
            req=SendPayload.model_validate({**SCOPE,"operation_id":"special-"+str(i),"payload":payload})
            self.assertIsInstance(native_media(req.payload),expected)
            self.client.send_file.return_value=message(observed,mid=71,text="")
            result=await (await self.session.prepare("send_payload",req))()
            self.assertTrue(result["payload_verified"],result)
            self.assertEqual(result["media"]["kind"],payload["kind"])
            self.assertNotIn("access_hash",encode(result))
            if payload["kind"]=="dice":
                self.assertEqual(result["native_random_value"],4)
                self.assertEqual(payload_metadata(observed)["value"],4)

    async def test_location_readback_distinguishes_confirmed_effect_from_exact_fields(self):
        req = SendPayload.model_validate({**SCOPE,"operation_id":"send","payload":LOCATION})
        # Observed on the real Test Network: valid native message, coordinates
        # shifted by the provider. Also exercise a substantial difference to
        # prove no arbitrary tolerance silently declares exact fidelity.
        for lat, lng in ((0.12500442289353025,-0.25000806390266994),(0.5,-0.25)):
            self.client.send_file.return_value = message(types.MessageMediaGeo(
                geo=types.GeoPoint(lat=lat,long=lng,access_hash=9)),mid=71,text="")
            result = await (await self.session.prepare("send_payload",req))()
            self.assertFalse(result["payload_verified"])
            self.assertEqual(result["payload_verification"],"provider_fields_differ")
            self.assertIn("latitude",result["differing_fields"])
            self.assertNotEqual(result["media"]["fields_sha256"],operation_intent("send_payload",req)["fields_sha256"])
            self.assertNotIn("access_hash",encode(result))
        # Wrong native type is not proof of the intended payload effect.
        self.client.send_file.return_value = message(BUTTONS[0][2],mid=71,text="")
        with self.assertRaisesRegex(TelyxError,"unconfirmed_native_payload"):
            await (await self.session.prepare("send_payload",req))()


class PayloadScenarioTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_and_partial_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            config(state)
            core = Core(state,adapter=FakeSession)
            try:
                plan = {"run_id":"invalid","steps":[step("one","send",{"text":"not sent"}),
                    step("two","send_payload",{"payload":{"kind":"location","latitude":91.0,
                        "longitude":ref("one","result","message_id")}})]}
                result = await core.dispatch("scenario_run",plan)
                self.assertEqual(result["error"]["kind"],"invalid_request",result)
                self.assertEqual(core.sessions["alice"].sent,[])
                plan = {"run_id":"valid","steps":[step("one","send",{"text":"fixture"}),
                    step("two","send_payload",{"payload":{"kind":"contact",
                        "phone_number":CONTACT["phone_number"],"first_name":ref("one","result","text")}})]}
                result = await core.dispatch("scenario_run",plan)
                self.assertTrue(result["ok"],result)
                self.assertNotIn(CONTACT["phone_number"],encode(result))
            finally:
                await core.close()
