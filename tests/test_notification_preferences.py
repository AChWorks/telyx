# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Shared native notification, media preset and own presence workflows."""
import copy
import json
import unittest
from datetime import datetime,timezone

from telethon import errors,functions,types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from telyx.values import digest
import test_peer_contexts as context

ACCOUNT={"network":"main","account":"alice"}
HUMAN=context.HUMAN.id
GROUP=peer_id(context.SUPERGROUP)
STAMP=datetime(2026,12,4,tzinfo=timezone.utc)


class NotificationPreferenceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=context.ContextTests.asyncSetUp
    asyncTearDown=context.ContextTests.asyncTearDown

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    async def call(self,method,**args):
        return await self.core.dispatch(method,{**ACCOUNT,**args})

    def fixture(self):
        self.grant()
        def notify():
            return types.PeerNotifySettings(show_previews=True,stories_muted=True,
                other_sound=types.NotificationSoundDefault(),
                ios_sound=types.NotificationSoundLocal("Private local","private-platform-data"),
                android_sound=types.NotificationSoundNone(),
                stories_other_sound=types.NotificationSoundNone())
        def preset(size):
            return types.AutoDownloadSettings(size,size*2,size*3,500,4,2,stories_preload=True)
        state={"notify":{key:notify() for key in ("users","chats","broadcasts",HUMAN,(GROUP,2),(GROUP,3))},
               "presets":{k:preset(v) for k,v in (("low",100),("medium",200),("high",300))},
               "status":types.UserStatusRecently(),"fault":None,"fanout":False}
        writes=[];calls=[]
        def selector(native):
            cats={types.InputNotifyUsers:"users",types.InputNotifyChats:"chats",types.InputNotifyBroadcasts:"broadcasts"}
            if type(native) in cats:
                return cats[type(native)]
            if isinstance(native,types.InputNotifyForumTopic):
                return peer_id(native.peer),native.top_msg_id
            return peer_id(native.peer)
        async def native(req):
            calls.append(req)
            bytes(req)
            if isinstance(req,functions.account.GetNotifySettingsRequest):
                return copy.deepcopy(state["notify"][selector(req.peer)])
            if isinstance(req,functions.messages.GetPeerDialogsRequest):
                mid=peer_id(req.peers[0].peer)
                return types.messages.PeerDialogs(
                    [types.Dialog(types.PeerUser(mid),5,4,4,1,0,0,0,copy.deepcopy(state["notify"][mid]))],
                    [],[],[],types.updates.State(0,0,STAMP,0,0))
            if isinstance(req,functions.messages.GetForumTopicsByIDRequest):
                tid=req.topics[0]
                return types.messages.ForumTopics(1,[types.ForumTopic(tid,STAMP,
                    types.PeerChannel(context.SUPERGROUP.id),"Fixture",0x6FB9F0,5,4,4,1,0,0,0,
                    types.PeerUser(101),copy.deepcopy(state["notify"][(GROUP,tid)]))],[],[],[],0)
            if isinstance(req,functions.account.GetNotifyExceptionsRequest):
                rows=[types.UpdateNotifySettings(types.NotifyPeer(types.PeerUser(HUMAN)),state["notify"][HUMAN]),
                      types.UpdateNotifySettings(types.NotifyForumTopic(types.PeerChannel(context.SUPERGROUP.id),2),
                                                 state["notify"][(GROUP,2)])]
                if state["fault"]=="duplicate":
                    rows.append(types.UpdateNotifySettings(rows[0].peer,types.PeerNotifySettings(silent=True)))
                elif state["fault"]=="private_topic":
                    rows.append(types.UpdateNotifySettings(types.NotifyForumTopic(types.PeerUser(context.BOT.id),4),
                                                         state["notify"][HUMAN]))
                elif state["fault"]=="partial":
                    rows.append(types.UpdateAutoSaveSettings())
                return types.Updates(rows,[],[],STAMP,0)
            if isinstance(req,functions.account.GetAutoDownloadSettingsRequest):
                if state["fault"]=="readback_flood" and writes:
                    raise errors.FloodWaitError(req,capture=3)
                return types.account.AutoDownloadSettings(**copy.deepcopy(state["presets"]))
            if isinstance(req,functions.users.GetUsersRequest):
                return [types.User(404 if state["fault"]=="wrong_actor" else 101,is_self=True,
                                  status=copy.deepcopy(state["status"]))]
            writes.append(req)
            if state["fault"]=="lost":
                raise ConnectionError()
            if isinstance(req,functions.account.UpdateNotifySettingsRequest):
                row=state["notify"][selector(req.peer)]
                for name in ("show_previews","silent","mute_until","stories_muted","stories_hide_sender"):
                    setattr(row,name,getattr(req.settings,name))
                row.other_sound=req.settings.sound
                if state["fault"]=="default_normalized" and isinstance(req.peer,types.InputNotifyForumTopic):
                    row.other_sound=None
                row.stories_other_sound=req.settings.stories_sound
                if state["fanout"]:
                    row.ios_sound=row.android_sound=req.settings.sound
                if state["fault"]=="unexpected_platform_change":
                    row.stories_ios_sound=types.NotificationSoundDefault()
                return state["fault"]!="false_ack"
            if isinstance(req,functions.account.SaveAutoDownloadSettingsRequest):
                selected="low" if req.low else "high" if req.high else "medium"
                state["presets"][selected]=copy.deepcopy(req.settings)
                if state["fault"]=="unexpected_preset_change":
                    state["presets"]["high"].photo_size_max=999
                return state["fault"]!="false_ack"
            if isinstance(req,functions.account.UpdateStatusRequest):
                if state["fault"]!="unchanged":
                    state["status"]=types.UserStatusOffline(STAMP) if req.offline else types.UserStatusOnline(STAMP)
                return state["fault"]!="false_ack"
            raise AssertionError(type(req))
        self.client.side_effect=native
        return state,writes,calls

    async def test_shared_category_peer_topic_sound_selection_and_omissions(self):
        state,writes,calls=self.fixture()
        before=await self.call("account_notification_read",category="users")
        self.assertTrue(before["ok"],before)
        self.assertEqual(before["result"]["notification_sounds"]["ios_sound"],{"kind":"local"})
        self.assertNotIn("private-platform-data",json.dumps(before))
        args={"operation_id":"sound","category":"users","value":{"sound":-123,"stories_sound":"default"}}
        r=await self.call("account_notification_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["notification_sounds"]["other_sound"],{"kind":"ringtone","document_id":-123})
        self.assertEqual(r["result"]["notification_sounds"]["stories_other_sound"],{"kind":"default"})
        self.assertEqual(r["result"]["notification_sound_fingerprints"]["ios_sound"],
                         before["result"]["notification_sound_fingerprints"]["ios_sound"])
        self.assertEqual(await self.call("account_notification_set",**args),r)
        state["fanout"]=True
        r=await self.call("dialog_configure",target="human",operation_id="peer-sound",field="notifications",
                          value={"sound":"none"})
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["notification_sounds"]["android_sound"],{"kind":"none"})
        state["fanout"]=False
        r=await self.call("topic_notifications_set",target="supergroup",topic_id=2,
                          operation_id="topic-sound",notifications={"sound":"inherit"})
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["notification_sounds"]["other_sound"],{"kind":"inherit"})
        self.assertIsInstance(state["notify"][(GROUP,3)].other_sound,types.NotificationSoundDefault)
        self.assertIsInstance(state["notify"]["chats"].other_sound,types.NotificationSoundDefault)
        self.assertEqual(len(writes),3)

    async def test_sound_readback_mismatch_and_false_ack_are_not_replayed(self):
        state,writes,_=self.fixture()
        state["fault"]="unexpected_platform_change"
        args={"operation_id":"mismatch","category":"users","value":{"sound":"none"}}
        r=await self.call("account_notification_set",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(await self.call("account_notification_set",**args),r)
        state["fault"]="false_ack"
        r=await self.call("dialog_configure",target="human",operation_id="false",field="notifications",
                          value={"sound":"none"})
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["error"]["reason"],"notification_ack_unconfirmed")
        self.assertIsNone(r.get("progress"))
        self.assertEqual(len(writes),2)

    async def test_exceptions_authority_partial_and_conflicting_native_rows(self):
        state,writes,calls=self.fixture()
        r=await self.call("account_notification_exceptions",category="chats",compare_sound=True,compare_stories=False)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["complete"])
        self.assertEqual(r["result"]["exceptions"][1]["topic_id"],2)
        self.assertIsInstance(calls[-1].peer,types.InputNotifyChats)
        self.assertFalse(calls[-1].compare_stories)
        self.grant("custom_access",methods=["account_notification_exceptions"],peer_ids=[HUMAN])
        r=await self.call("account_notification_exceptions")
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["peer_selection_partial"])
        self.assertEqual([row["marked_id"] for row in r["result"]["exceptions"]],[HUMAN])
        self.grant()
        state["fault"]="partial"
        r=await self.call("account_notification_exceptions")
        self.assertFalse(r["result"]["complete"])
        state["fault"]="duplicate"
        r=await self.call("account_notification_exceptions")
        self.assertEqual(r["error"]["kind"],"notification_exception_identity_unconfirmed")
        self.assertEqual(writes,[])

    async def test_private_bot_topic_notification_exception(self):
        state,writes,_=self.fixture()
        state["fault"]="private_topic"
        r=await self.call("account_notification_exceptions")
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["complete"])
        row=r["result"]["exceptions"][-1]
        self.assertEqual((row["marked_id"],row["topic_id"]),(context.BOT.id,4))
        self.assertEqual(writes,[])

    async def test_topic_default_normalization_retains_ack_without_false_success(self):
        state,writes,_=self.fixture()
        state["notify"][(GROUP,2)].other_sound=None
        state["fault"]="default_normalized"
        args={"target":"supergroup","topic_id":2,"operation_id":"default-normalized",
              "notifications":{"sound":"default"}}
        r=await self.call("topic_notifications_set",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["error"]["reason"],"forum_topic_effect_unconfirmed")
        self.assertEqual(r["progress"]["stage"],"native_notification_ack")
        self.assertEqual(r["progress"]["requested"],{"sound":"default"})
        self.assertNotIn("private-platform-data",json.dumps(r))
        self.assertEqual(await self.call("topic_notifications_set",**args),r)
        self.assertEqual(len(writes),1)

    async def test_autodownload_ack_survives_rate_limited_readback(self):
        state,writes,_=self.fixture()
        before=(await self.call("account_autodownload_read"))["result"]["presets"]
        state["fault"]="readback_flood"
        args={"operation_id":"flood","preset":"medium","value":{"photo_size_max":201}}
        r=await self.call("account_autodownload_set",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["error"]["provider_error"],"FloodWaitError")
        self.assertEqual(r["error"]["retry_after"],3)
        self.assertEqual(r["error"]["provider_request"],"GetAutoDownloadSettingsRequest")
        progress=r["progress"]
        self.assertEqual(progress["stage"],"native_autodownload_ack")
        self.assertEqual(progress["prior"],before["medium"])
        self.assertEqual(progress["requested"]["photo_size_max"],201)
        self.assertEqual(progress["prior_presets_sha256"],digest(before))
        self.assertEqual(progress["requested_presets_sha256"],
                         digest({**before,"medium":{**before["medium"],"photo_size_max":201}}))
        self.assertEqual(await self.call("account_autodownload_set",**args),r)
        self.assertEqual(len(writes),1)
        state["fault"]=None
        after=(await self.call("account_autodownload_read"))["result"]["presets"]
        self.assertEqual(digest(after),progress["requested_presets_sha256"])

    async def test_retained_exception_evidence_respects_changed_peer_grant(self):
        state,writes,calls=self.fixture()
        plan={"run_id":"notify-exceptions","steps":[
            {"id":"inventory","action":"account_notification_exceptions","scope":ACCOUNT,"args":{}}
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.grant("custom_access",methods=["scenario_status","scenario_run","account_notification_exceptions"],
                   peer_ids=[HUMAN])
        result=await self.core.dispatch("scenario_status",{"run_id":plan["run_id"]})
        self.assertEqual(result["error"]["kind"],"authority_peer_denied",result)
        self.assertEqual(writes,[])

    async def test_autodownload_exact_preset_patch_and_noop(self):
        state,writes,_=self.fixture()
        before=(await self.call("account_autodownload_read"))["result"]["presets"]
        for key in ("low","medium","high"):
            args={"operation_id":key,"preset":key,"value":{"disabled":True,"video_size_max":2**34}}
            r=await self.call("account_autodownload_set",**args)
            self.assertTrue(r["ok"],r)
            self.assertEqual(r["result"]["photo_size_max"],before[key]["photo_size_max"])
            self.assertEqual(r["result"]["video_size_max"],2**34)
            self.assertTrue(r["result"]["stories_preload"])
            self.assertEqual(await self.call("account_autodownload_set",**args),r)
            self.assertEqual(bool(writes[-1].low),key=="low")
            self.assertEqual(bool(writes[-1].high),key=="high")
        r=await self.call("account_autodownload_set",operation_id="noop",preset="high",value={"disabled":True})
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),3)
        state["fault"]="unexpected_preset_change"
        r=await self.call("account_autodownload_set",operation_id="mismatch",preset="low",value={"disabled":False})
        self.assertEqual(r["outcome"],"outcome_unknown",r)

    async def test_presence_transient_and_unconfirmed_effect(self):
        state,writes,_=self.fixture()
        r=await self.call("account_status_read")
        self.assertEqual(r["result"]["status"],"recently")
        r=await self.call("account_status_set",operation_id="online",offline=False)
        self.assertTrue(r["ok"],r)
        self.assertTrue(r["result"]["transient"])
        self.assertEqual(r["result"]["status"],"online")
        r=await self.call("account_status_set",operation_id="offline",offline=True)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["status"],"offline")
        state["fault"]="unchanged"
        args={"operation_id":"unchanged","offline":False}
        r=await self.call("account_status_set",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"],{"stage":"native_presence_ack","requested_status":"online","prior_status":"offline"})
        self.assertEqual(await self.call("account_status_set",**args),r)
        state["fault"]="wrong_actor"
        r=await self.call("account_status_read")
        self.assertEqual(r["error"]["kind"],"account_identity_changed")
        self.assertEqual(len(writes),3)

    async def test_strict_models_and_composed_patch_references(self):
        state,writes,_=self.fixture()
        for i,(method,args) in enumerate((
            ("account_notification_set",{"category":"users","value":{"sound":True}}),
            ("account_notification_set",{"category":"users","value":{"silent":"true"}}),
            ("account_notification_set",{"category":"users","value":{"sound":0}}),
            ("account_notification_set",{"category":"users","value":{"sound":2**63}}),
            ("account_notification_set",{"category":"users","value":{"unknown":True}}),
            ("account_autodownload_set",{"preset":"low","value":{"disabled":"true"}}),
            ("account_autodownload_set",{"preset":"low","value":{"photo_size_max":2**31}}),
            ("account_autodownload_set",{"preset":"low","value":{}}),
            ("account_status_set",{"offline":"false"}))):
            r=await self.call(method,operation_id=f"invalid-{i}",**args)
            self.assertEqual(r["error"]["kind"],"invalid_request",r)
        self.assertEqual(writes,[])
        plan={"run_id":"composed-notifications","steps":[
            {"id":"fixture","action":"fixture","args":{"value":{"sound":61,"size":2**34}}},
            {"id":"sound","action":"account_notification_set","scope":ACCOUNT,
             "args":{"category":"users","value":{"sound":{"$ref":"fixture","path":["result","sound"]}}}},
            {"id":"topic","action":"topic_notifications_set","scope":{**ACCOUNT,"target":"supergroup"},
             "args":{"topic_id":2,"notifications":{"sound":{"$ref":"sound","path":["result","notification_sounds","other_sound","document_id"]}}}},
            {"id":"download","action":"account_autodownload_set","scope":ACCOUNT,
             "args":{"preset":"medium","value":{"video_size_max":{"$ref":"fixture","path":["result","size"]}}}}
        ]}
        r=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["status"],"passed",r)
        self.assertEqual((await self.core.dispatch("scenario_run",plan))["status"],"passed")
        self.assertEqual(len(writes),3)
