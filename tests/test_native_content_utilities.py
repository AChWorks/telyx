# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native TL and Core acceptance for explicit translation, transcription and packs."""
import copy
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from telyx.models import CORE_METHODS
from telyx.message_content import projected_entities
from telyx.store import encode
from fixture_peers import ContextFixture, HUMAN, OTHER_CHANNEL, SUPERGROUP, native_message
from fixture_chats import ACCOUNT
from fixture_scenarios import ref, step

STAMP = datetime(2026, 12, 7, tzinfo=timezone.utc)
BIG = 6234567890123456789
TX = 5123456789012345678
SET = 1234567890123456789
SCOPE = {**ACCOUNT, "target": "human"}


def sticker_set(kind="custom_emoji", short="fixture_pack", count=2):
    return types.StickerSet(SET, 999, "Fixture pack", short, count, 14,
                            emojis=kind=="custom_emoji", masks=kind=="masks", installed_date=STAMP)


def sticker(mid=BIG, kind="custom_emoji", set_id=SET):
    reference = types.InputStickerSetID(set_id, 999)
    attr = (types.DocumentAttributeCustomEmoji("🙂", reference, free=True, text_color=True)
            if kind=="custom_emoji" else types.DocumentAttributeSticker("🙂", reference, mask=kind=="masks"))
    return types.Document(mid, 999, b"private-reference", STAMP, "application/x-tgsticker", 345, 2,
                          [attr, types.DocumentAttributeImageSize(100, 100)])


class NativeContentUtilityTests(ContextFixture, unittest.IsolatedAsyncioTestCase):
    def grant(self, mode="full_management", **kwargs):
        self.core.accounts["alice"].ai_access = AccountAccess(mode=mode, **kwargs)

    async def account(self, method, **args):
        return await self.core.dispatch(method, {**ACCOUNT, **args})

    def fixture(self):
        self.grant()
        self.client.is_connected = Mock(return_value=True)
        self.client._no_updates = False
        messages = {mid:native_message(HUMAN, mid=mid, text="Fixture", outgoing=False)
                    for mid in (71, 72)}
        calls, state = [], {}
        async def read(entity, *, ids):
            if isinstance(ids, list):
                rows = [copy.deepcopy(messages.get(mid)) for mid in ids]
                return rows[::-1] if state.get("reorder") else rows
            return copy.deepcopy(messages.get(ids))
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req, functions.messages.TranslateTextRequest):
                self.assertEqual(peer_id(req.peer), HUMAN.id)
                self.assertEqual(req.to_lang, "fa")
                if state.get("translate_error"):
                    raise state["translate_error"]
                if state.get("revoke"):
                    self.grant("custom_access", methods=["message_translate"], peer_ids=[peer_id(OTHER_CHANNEL)])
                values = [types.TextWithEntities("🙂سلام", [types.MessageEntityBold(0,2)]) for _ in req.id]
                if state.get("bad_span"):
                    values[0].entities = [types.MessageEntityBold(1,1)]
                if "translation_entities" in state:
                    values[0] = types.TextWithEntities(*state["translation_entities"])
                if state.get("partial"):
                    values.pop()
                if state.get("redact"):
                    values[0] = types.TextWithEntities("https://example.test/?token=fixture-private", [])
                return types.messages.TranslateResult(values)
            if isinstance(req, functions.messages.TranscribeAudioRequest):
                self.assertEqual(peer_id(req.peer), HUMAN.id)
                if state.get("transcribe_error"):
                    raise state["transcribe_error"]
                return types.messages.TranscribedAudio(TX, "fixture partial", pending=True,
                    trial_remains_num=1, trial_remains_until_date=STAMP)
            if isinstance(req, (functions.messages.GetAllStickersRequest, functions.messages.GetMaskStickersRequest,
                                functions.messages.GetEmojiStickersRequest)):
                kind = ("custom_emoji" if isinstance(req, functions.messages.GetEmojiStickersRequest) else
                        "masks" if isinstance(req, functions.messages.GetMaskStickersRequest) else "stickers")
                if req.hash==0:
                    return types.messages.AllStickersNotModified()
                return types.messages.AllStickers(2, [sticker_set(kind)])
            if isinstance(req, functions.messages.GetStickerSetRequest):
                self.assertEqual(req.stickerset.short_name,"fixture_pack")
                rows = [sticker(), sticker(BIG+1)]
                if state.get("foreign_set"):
                    rows[0] = sticker(set_id=SET+1)
                if state.get("partial_pack"):
                    rows[1] = types.DocumentEmpty(BIG+1)
                if state.get("special_set"):
                    rows[0].attributes[0].stickerset = types.InputStickerSetAnimatedEmoji()
                return types.messages.StickerSet(sticker_set(short="other" if state.get("wrong_pack") else "Fixture_Pack"),
                    [types.StickerPack("🙂",[BIG,BIG+1])], [types.StickerKeyword(BIG,["fixture"])], rows)
            if isinstance(req, functions.messages.GetCustomEmojiDocumentsRequest):
                if state.get("foreign_doc"):
                    return [sticker(BIG+99)]
                if state.get("wrong_kind"):
                    return [sticker(kind="stickers")]
                if state.get("duplicate_doc"):
                    return [sticker(), sticker()]
                rows = [sticker(BIG+1), sticker()] if state.get("complete_emoji") else [types.DocumentEmpty(BIG+1), sticker()]
                return [row for row in rows if row.id in req.document_id]
            raise AssertionError(type(req))
        self.client.get_messages.side_effect = read
        self.client.side_effect = native
        return messages, calls, state

    async def test_translation_order_utf16_and_provider_native_only(self):
        _, calls, state = self.fixture()
        result = await self.call("human","message_translate",message_ids=[72,71],to_lang="fa")
        self.assertTrue(result["ok"],result)
        self.assertEqual(calls[0].id,[72,71])
        self.assertIsNone(calls[0].text)
        rows = result["result"]["messages"]
        self.assertEqual([row["message_id"] for row in rows],[72,71])
        self.assertEqual(rows[0]["entities"],[{"kind":"MessageEntityBold","offset":0,"length":2}])
        self.assertEqual(rows[0]["entity_offsets"],"telegram_utf16")
        self.assertTrue(result["result"]["complete"])
        self.assertEqual(len(calls),1)
        self.assertEqual(self.client.get_messages.await_count,1)
        state["redact"] = True
        response = await self.call("human","message_translate",message_ids=[71],to_lang="fa")
        self.assertTrue(response["ok"],response)
        self.assertNotIn("fixture-private",str(response))

    async def test_translation_refuses_wrong_selection_and_incomplete_native_vector(self):
        messages,calls,state = self.fixture()
        args = {"message_ids":[71,72],"to_lang":"fa"}
        state["reorder"] = True
        denied = await self.call("human","message_translate",**args)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(len(calls),0)
        state.clear()
        messages[72] = native_message(OTHER_CHANNEL,mid=72)
        denied = await self.call("human","message_translate",**args)
        self.assertFalse(denied["ok"],denied)
        self.assertEqual(len(calls),0)
        messages[72] = native_message(HUMAN,mid=72)
        for flag, expected in (("partial","translation_result_identity_unconfirmed"),
                              ("bad_span","translation_entities_unconfirmed")):
            state.clear(); state[flag]=True
            result=await self.call("human","message_translate",**args)
            self.assertFalse(result["ok"],result)
            self.assertEqual(result["error"]["kind"],expected)
        state.clear(); state["translate_error"]=errors.BadRequestError(None,"TRANSLATE_REQ_QUOTA_EXCEEDED",400)
        result=await self.call("human","message_translate",**args)
        self.assertEqual(result["error"]["provider_identifier"],"TRANSLATE_REQ_QUOTA_EXCEEDED")
        state.clear(); state["revoke"]=True
        result=await self.call("human","message_translate",**args)
        self.assertFalse(result["ok"],result)
        self.assertEqual(result["error"]["kind"],"authority_peer_denied")
        self.assertNotIn("result",result)

    async def test_translation_custom_emoji_exact_json_id_and_valid_nested_spans(self):
        _, calls, state = self.fixture()
        text = "A🙂B"
        entities = [types.MessageEntityBold(0,4),
                    types.MessageEntityCustomEmoji(1,2,BIG),
                    types.MessageEntityItalic(1,3),
                    types.MessageEntityUnderline(3,1)]
        state["translation_entities"] = (text, entities)
        result = await self.call("human","message_translate",message_ids=[71],to_lang="fa")
        self.assertTrue(result["ok"],result)
        value = json.loads(json.dumps(result))["result"]["messages"][0]
        self.assertEqual(value["text"],text)
        self.assertEqual(value["entity_offsets"],"telegram_utf16")
        self.assertEqual(value["entities"],[
            {"kind":"MessageEntityBold","offset":0,"length":4},
            {"kind":"MessageEntityCustomEmoji","offset":1,"length":2,"document_id":str(BIG)},
            {"kind":"MessageEntityItalic","offset":1,"length":3},
            {"kind":"MessageEntityUnderline","offset":3,"length":1}])
        # Historical projection still exposes the native numeric field.
        self.assertEqual(projected_entities(entities,text)[1]["document_id"],BIG)
        resolved = await self.account("custom_emoji_read",document_ids=[value["entities"][1]["document_id"]])
        self.assertTrue(resolved["ok"],resolved)
        self.assertEqual(calls[-1].document_id,[BIG])
        self.assertEqual(resolved["result"]["documents"][0]["custom_emoji_id"],str(BIG))

    async def test_translation_rejects_intrinsically_invalid_native_spans(self):
        _, _, state = self.fixture()
        for offset,length in ((1,-1),(1,0),(-1,2),(2,1)):
            with self.subTest(offset=offset,length=length):
                state["translation_entities"] = ("AB",[types.MessageEntityBold(offset,length)])
                result = await self.call("human","message_translate",message_ids=[71],to_lang="fa")
                self.assertFalse(result["ok"],result)
                self.assertEqual(result["error"]["kind"],"translation_entities_unconfirmed")
                self.assertNotIn("result",result)

    async def test_transcription_pending_update_exact_replay_and_wait(self):
        _,calls,_=self.fixture()
        cursor=await self.call("human","checkpoint")
        self.assertTrue(cursor["ok"],cursor)
        result=await self.call("human","message_transcribe",message_id=71,operation_id="transcribe-1")
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["outcome"],"confirmed")
        value=result["result"]
        self.assertTrue(value["pending"])
        self.assertFalse(value["complete"])
        self.assertEqual(value["transcription_id"],str(TX))
        self.assertEqual(value["trial_remains_num"],1)
        before=len(calls)
        # Ordinary native updates have exact peer and message; no extra
        # native message fetch is needed to correlate them.
        reads=self.client.get_messages.await_count
        for peer,mid,tx,pending in ((types.PeerUser(HUMAN.id),72,TX,False),
                                    (types.PeerUser(HUMAN.id),71,TX+1,False),
                                    (types.PeerUser(HUMAN.id),71,TX,True),
                                    (types.PeerUser(HUMAN.id),71,TX,False)):
            update=types.UpdateTranscribedAudio(peer,mid,tx,"fixture transcript",pending=pending)
            bytes(update)
            await self.session._observe_raw(self.client,update)
        self.assertEqual(self.client.get_messages.await_count,reads)
        final=await self.call("human","wait_event",after=cursor["result"]["cursor"],timeout_seconds=0.0,
            match={"kind":"message_transcription","message_id":71,"transcription_id":str(TX),"complete":True})
        self.assertTrue(final["ok"],final)
        self.assertEqual(final["result"]["text"],"fixture transcript")
        self.assertFalse(final["result"]["pending"])
        replay=await self.call("human","message_transcribe",message_id=71,operation_id="transcribe-1")
        self.assertTrue(replay["ok"],replay)
        self.assertFalse(replay["result"]["complete"]) # original ack, not retroactive evidence
        self.assertEqual(len(calls),before)
        self.assertFalse(self.core.journal.has_confirmed_send(encode(["main","alice","human"]),71))

    async def test_transcription_grants_preflight_rejection_and_uncertainty(self):
        messages,calls,state=self.fixture()
        self.grant("read_only")
        ok=await self.call("human","message_translate",message_ids=[71],to_lang="fa")
        self.assertTrue(ok["ok"],ok)
        before=len(calls)
        deny=await self.call("human","message_transcribe",message_id=71,operation_id="denied")
        self.assertFalse(deny["ok"],deny)
        self.assertEqual(len(calls),before)
        self.grant()
        messages[71]=native_message(OTHER_CHANNEL,mid=71)
        bad=await self.call("human","message_transcribe",message_id=71,operation_id="bad-source")
        self.assertEqual(bad["outcome"],"not_submitted",bad)
        self.assertFalse(bad["error"]["effect_dispatched"])
        self.assertEqual(len(calls),before)
        messages[71]=native_message(HUMAN,mid=71,outgoing=False)
        for key,error,outcome in (
                ("premium",errors.PremiumAccountRequiredError(None),"provider_rejected"),
                ("missing",errors.BadRequestError(None,"MSG_VOICE_MISSING",400),"provider_rejected"),
                ("failed",errors.BadRequestError(None,"TRANSCRIPTION_FAILED",400),"outcome_unknown"),
                ("lost",ConnectionError(),"outcome_unknown")):
            state["transcribe_error"]=error
            result=await self.call("human","message_transcribe",message_id=71,operation_id=key)
            self.assertEqual(result["outcome"],outcome,result)
            count=len(calls)
            again=await self.call("human","message_transcribe",message_id=71,operation_id=key)
            self.assertEqual(again["outcome"],outcome,again)
            self.assertEqual(len(calls),count)
        self.assertEqual(result["progress"]["stage"],"native_transcription_submitting")

    async def test_forum_translation_and_transcription_update_route(self):
        from test_topic_interactions import TopicInteractions
        messages, calls = TopicInteractions.fixture(self)
        self.client.is_connected = Mock(return_value=True)
        self.client._no_updates = False
        entity = copy.deepcopy(SUPERGROUP)
        entity.forum = True
        lookup = self.client.get_entity.side_effect
        self.client.get_entity.side_effect = lambda selector: entity if selector == peer_id(entity) else lookup(selector)
        original = self.client.side_effect
        async def native(req):
            if isinstance(req, functions.messages.TranslateTextRequest):
                calls.append(req)
                return types.messages.TranslateResult([types.TextWithEntities("translated", []) for _ in req.id])
            if isinstance(req, functions.messages.TranscribeAudioRequest):
                calls.append(req)
                return types.messages.TranscribedAudio(TX, "partial", pending=True)
            return await original(req)
        self.client.side_effect = native
        bad = await self.call("supergroup", "message_translate", topic_id=2, message_ids=[10,11], to_lang="fa")
        self.assertFalse(bad["ok"], bad)
        self.assertFalse(any(isinstance(r,functions.messages.TranslateTextRequest) for r in calls))
        good = await self.call("supergroup", "message_translate", topic_id=2, message_ids=[10], to_lang="fa")
        self.assertTrue(good["ok"], good)
        self.assertEqual(good["result"]["topic_id"], 2)
        cursor = await self.call("supergroup", "checkpoint")
        ack = await self.call("supergroup", "message_transcribe", topic_id=2, message_id=10, operation_id="topic-tx")
        self.assertTrue(ack["ok"], ack)
        self.assertEqual(ack["result"]["topic_id"],2)
        for mid in (11,10):
            await self.session._observe_raw(self.client, types.UpdateTranscribedAudio(types.PeerChannel(entity.id), mid, TX, "transcript"))
        result = await self.call("supergroup", "wait_event", after=cursor["result"]["cursor"], timeout_seconds=0.0,
            match={"kind":"message_transcription","topic_id":2,"message_id":10,"transcription_id":str(TX),"complete":True})
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["topic_id"],2)

    async def test_monoforum_content_authority_and_update_isolation(self):
        from test_monoforum_management import MonoforumManagementTests
        alias,mid,_,mono,users,_,_,_,enable=await MonoforumManagementTests.fixture(self,count=2)
        enable()
        self.client.is_connected=Mock(return_value=True)
        self.client._no_updates=False
        messages={}
        for message_id,user in zip((71,72),users):
            message=native_message(mono,mid=message_id,outgoing=False)
            message.saved_peer_id=types.PeerUser(user.id)
            messages[message_id]=message
        async def read(entity,*,ids):
            return [messages[i] for i in ids] if isinstance(ids,list) else messages.get(ids)
        self.client.get_messages.side_effect=read
        original=self.client.side_effect
        content_calls=[]
        async def native(req):
            if isinstance(req,functions.messages.TranslateTextRequest):
                content_calls.append(req)
                return types.messages.TranslateResult([types.TextWithEntities("translated",[]) for _ in req.id])
            if isinstance(req,functions.messages.TranscribeAudioRequest):
                content_calls.append(req)
                return types.messages.TranscribedAudio(TX,"partial",pending=True)
            return await original(req)
        self.client.side_effect=native
        methods=["message_translate","message_transcribe","checkpoint","events","wait_event","operation"]
        self.grant("custom_access",methods=methods,peer_ids=[mid,users[0].id])
        bad=await self.call(alias,"message_translate",thread_peer_id=users[0].id,message_ids=[71,72],to_lang="fa")
        self.assertFalse(bad["ok"],bad)
        self.assertEqual(content_calls,[])
        denied=await self.call(alias,"message_translate",thread_peer_id=users[1].id,message_ids=[72],to_lang="fa")
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        good=await self.call(alias,"message_translate",thread_peer_id=users[0].id,message_ids=[71],to_lang="fa")
        self.assertTrue(good["ok"],good)
        cursor=await self.call(alias,"checkpoint")
        self.assertTrue(cursor["ok"],cursor)
        ack=await self.call(alias,"message_transcribe",thread_peer_id=users[0].id,message_id=71,operation_id="mono-tx")
        self.assertTrue(ack["ok"],ack)
        for message_id in (72,71):
            await self.session._observe_raw(self.client,types.UpdateTranscribedAudio(types.PeerChannel(mono.id),message_id,TX,"transcript"))
        denied=await self.call(alias,"wait_event",after=cursor["result"]["cursor"],timeout_seconds=0.0,
            match={"kind":"message_transcription","message_id":72,"complete":True})
        self.assertFalse(denied["ok"],denied)
        good=await self.call(alias,"wait_event",after=cursor["result"]["cursor"],timeout_seconds=0.0,
            match={"kind":"message_transcription","message_id":71,"complete":True})
        self.assertTrue(good["ok"],good)
        self.assertEqual(good["result"]["thread_peer_id"],users[0].id)
        self.grant("custom_access",methods=methods,peer_ids=[mid,users[1].id])
        replay=await self.call(alias,"operation",operation_id="mono-tx")
        self.assertEqual(replay["error"]["kind"],"authority_peer_denied")

    async def test_pack_reads_exact_metadata_and_native_hash_collision(self):
        _,calls,state=self.fixture()
        for kind in ("stickers","masks","custom_emoji"):
            result=await self.account("sticker_sets_list",kind=kind)
            self.assertTrue(result["ok"],result)
            self.assertEqual(result["result"]["sets"][0]["kind"],kind)
            self.assertEqual([r.hash for r in calls[-2:]],[0,1])
        result=await self.account("sticker_set_read",short_name="fixture_pack")
        self.assertTrue(result["ok"],result)
        value=result["result"]
        self.assertTrue(value["complete"])
        self.assertEqual(value["documents"][0]["custom_emoji_id"],str(BIG))
        self.assertEqual(value["documents"][0]["sticker_set"],{"set_id":str(SET),"short_name":"Fixture_Pack"})
        self.assertEqual(value["emoji_associations"][0]["document_ids"],[str(BIG),str(BIG+1)])
        self.assertEqual(value["keywords"],[{"document_id":str(BIG),"keywords":["fixture"]}])
        self.assertNotIn("access_hash",str(value))
        self.assertNotIn("private-reference",str(value))
        state["partial_pack"]=True
        partial=await self.account("sticker_set_read",short_name="fixture_pack")
        self.assertFalse(partial["result"]["complete"])
        self.assertEqual(partial["result"]["unresolved_document_ids"],[str(BIG+1)])
        state.clear();state["special_set"]=True
        special=await self.account("sticker_set_read",short_name="fixture_pack")
        self.assertTrue(special["ok"],special)
        for flag,error in (("wrong_pack","sticker_set_identity_unconfirmed"),
                           ("foreign_set","sticker_document_set_mismatch")):
            state.clear();state[flag]=True
            bad=await self.account("sticker_set_read",short_name="fixture_pack")
            self.assertEqual(bad["error"]["kind"],error,bad)

    async def test_custom_emoji_exact_decimal_ids_partial_and_invalid_vectors(self):
        _,calls,state=self.fixture()
        args={"document_ids":[str(BIG),BIG+1]}
        result=await self.account("custom_emoji_read",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(calls[-1].document_id,[BIG,BIG+1])
        self.assertFalse(result["result"]["complete"])
        self.assertEqual(result["result"]["missing_document_ids"],[str(BIG+1)])
        self.assertEqual(result["result"]["documents"][0]["custom_emoji_id"],str(BIG))
        state["complete_emoji"]=True
        result=await self.account("custom_emoji_read",**args)
        self.assertTrue(result["result"]["complete"],result)
        self.assertEqual([row["document_id"] for row in result["result"]["documents"]],[str(BIG),str(BIG+1)])
        for flag in ("foreign_doc","wrong_kind","duplicate_doc"):
            state.clear();state[flag]=True
            result=await self.account("custom_emoji_read",**args)
            self.assertFalse(result["ok"],result)
        before=len(calls)
        for ids in ([BIG,str(BIG)],["9223372036854775808"],[True],[]):
            result=await self.account("custom_emoji_read",document_ids=ids)
            self.assertEqual(result["error"]["kind"],"invalid_request",result)
        self.assertEqual(len(calls),before)

    async def test_content_utility_scenario_and_capability_registry(self):
        _,calls,state=self.fixture()
        state["complete_emoji"]=True
        plan={"run_id":"content-utilities","steps":[
            step("translate","message_translate",{"message_ids":[71],"to_lang":"fa"},SCOPE),
            step("check","assert",{"actual":ref("translate","result","complete"),"equals":True}),
            step("emoji","custom_emoji_read",{"document_ids":[str(BIG),str(BIG+1)]},ACCOUNT),
            step("emoji_id","assert",{"actual":ref("emoji","result","documents",0,"custom_emoji_id"),"equals":str(BIG)}),
            step("transcribe","message_transcribe",{"message_id":71},SCOPE),
            step("pending","assert",{"actual":ref("transcribe","result","pending"),"equals":True}),
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        before=len(calls)
        replay=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(replay["ok"],replay)
        self.assertEqual(len(calls),before)
        for name in ("message_translate","message_transcribe","sticker_sets_list","sticker_set_read","custom_emoji_read"):
            self.assertTrue(CORE_METHODS[name].scenario)
            capability=await self.core.dispatch("capabilities",{"method":name,"include_schema":True})
            self.assertTrue(capability["ok"],capability)
